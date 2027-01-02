#!/usr/bin/env python3
"""Check direct test discovery and reject inputs that change during a sweep."""

from argparse import ArgumentParser, Namespace
import json
import ntpath
import os
from pathlib import Path
from signal import SIGINT
from subprocess import PIPE, CompletedProcess, run
import sys
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import direct_burndown as tracker, direct_discovery


def native_target():
    return next((t for t in tracker.TARGETS if tracker.direct_runner(t, tracker.ROOT) == ()), "x86_64-linux")


def runner_aliases():
    with (patch("platform.system", return_value="Linux"), patch("platform.machine", return_value="x86_64"),
          patch("shutil.which", side_effect={"qemu-riscv64-static": "/tools/qemu-riscv64-static"}.get)):
        for target in ("riscv64-linux", "rv64-linux"):
            if tracker.direct_runner(target, tracker.ROOT) != ("/tools/qemu-riscv64-static",):
                raise AssertionError(f"missed static QEMU runner for {target}")


def slab_inputs():
    from direct_host import OutputMismatch
    from test_linux_slab import limit_heap

    slab = Path("tests/qq/linux_slab.qq")
    nested = slab.parent / "nested" / slab.name
    for source, target, runner, args, limit in (
        (slab, "x86_64-linux", [], ["--check-reuse"], limit_heap),
        (slab, "aarch64-linux", ["qemu-aarch64"], ["--check-reuse"], None),
        (slab, "riscv64-linux", ["qemu-riscv64"], [], None),
        (nested, "x86_64-linux", [], [], None),
    ):
        command = [*runner, "program"]
        result = CompletedProcess(command, 0, b"ok\n" if source == slab else b"", b"")
        with patch.object(sys, "platform", "linux"), patch("subprocess.run", return_value=result) as invoke:
            tracker.direct_programs.exercise(source, target, command, tracker.ROOT)
        expected = [*runner, "program", *args]
        call = invoke.call_args
        if invoke.call_count != 1 or call.args[0] != expected or call.kwargs.get("preexec_fn") is not limit:
            raise AssertionError((source, target, invoke.call_args_list))

    maps = slab.with_name("linux_maps.qq")
    for source, target, command, gates in (
        (maps, "aarch64-linux", ["qemu-aarch64", "program"], 7),
        (maps, "riscv64-linux", ["program"], 7),
        (maps, "x86_64-windows", ["program"], 7),
        (nested.with_name(maps.name), "x86_64-linux", ["program"], 0),
        (maps, "aarch64-linux", ["qemu-aarch64", "program"], 6),
    ):
        result = CompletedProcess(command, 0, b"READY\n" * gates + b"ok\n" if gates else b"", b"")
        with patch.object(sys, "platform", "linux"), patch("subprocess.run", return_value=result) as invoke:
            try:
                tracker.direct_programs.exercise(source, target, command, tracker.ROOT)
            except OutputMismatch:
                if gates != 6:
                    raise
            else:
                if gates == 6:
                    raise AssertionError("accepted an incomplete mapping sequence")
        if invoke.call_count != 1 or invoke.call_args.kwargs.get("input") != (b"x" * 7 if gates else None):
            raise AssertionError((source, target, invoke.call_args_list))


def platform_inputs(qq):
    fixture = Path("tests/qq/net_udp_darwin_abi.qq")
    nested = fixture.parent / "nested" / fixture.name
    poll = Path("tests/qq/poll_file_fds.qq")
    for target in tracker.TARGETS:
        if (tracker.direct_programs.runnable(fixture, target) != (target == "aarch64")
                or not tracker.direct_programs.runnable(nested, target)):
            raise AssertionError((fixture, target))
        command = ["runner", "program"]
        result = CompletedProcess(command, 0, b"", b"")
        with patch.object(tracker.direct_programs.subprocess, "run", return_value=result) as invoke:
            for case in (poll, poll.parent / "nested" / poll.name):
                tracker.direct_programs.exercise(case, target, command, tracker.ROOT)
        expected = [*command, "windows"] if target == tracker.WINDOWS else command
        if [call.args[0] for call in invoke.call_args_list] != [expected, command]:
            raise AssertionError((target, invoke.call_args_list))
    if not qq:
        return
    # Both builds can be checked without a host runner. The scripted image must
    # reach the oracle and its failure must be visible separately from native runs.
    args = Namespace(bin=qq.resolve(), target=["x86_64-linux", "aarch64"], std=tracker.ROOT / "std",
                     wine=None, suite=["tests"], dev=False, filter=[fixture.name])
    call = Mock(side_effect=AssertionError("bad packet"))
    emulator = Namespace(UcError=RuntimeError, UC_ARCH_ARM64=2, uc_arch_supported=lambda arch: True)
    modules = {"unicorn": emulator, "test_a64_darwin_udp": Namespace(emulate=call)}
    with patch.object(tracker, "direct_runner", return_value=None), patch.dict(sys.modules, modules):
        result = tracker.analyze(args)
    counts = {"x86_64-linux/other platform builds": {"total": 1, "passed": 1},
              "aarch64/test program builds": {"total": 1, "passed": 1},
              "aarch64/test program emulations": {"total": 1, "passed": 0}}
    if (result["counts"] != counts or result["blocked"] or len(result["gaps"]) != 1
            or "bad packet" not in result["gaps"][0]["detail"] or call.call_count != 1
            or not call.call_args.args[0].startswith(b"\xcf\xfa\xed\xfe")
            or result["build_only"] != {"x86_64-linux": [fixture.as_posix()]}):
        raise AssertionError(result)

    # Missing ARM64 support blocks the probe even on a host with a native runner.
    args.target = ["aarch64"]
    emulator.uc_arch_supported = lambda arch: False
    blocked = [{"name": fixture.as_posix(), "reason": "missing dependency"}]
    for available in (None, emulator):
        modules["unicorn"] = available
        with patch.object(tracker, "direct_runner", return_value=()), patch.dict(sys.modules, modules):
            result = tracker.analyze(args)
        if (result["blocked"] != {"aarch64/test program emulations": blocked} or call.call_count != 1
                or result["clusters"] != {"missing dependency": 1} or result["gaps"][0]["name"] != "unicorn"
                or result["counts"] != {"aarch64/test program builds": {"total": 1, "passed": 1},
                                        "aarch64/execution": {"total": 1, "passed": 0}}):
            raise AssertionError(result)

    # Start a fresh interpreter so an earlier import cannot hide an eager tomllib dependency.
    target = native_target()
    if tracker.direct_runner(target, tracker.ROOT) is not None:
        program = ("import sys\nsys.modules['tomllib'] = None\n"
                   "from tools.direct_burndown import main\nsys.exit(main())")
        p = run([sys.executable, "-B", "-c", program, "--bin", qq.resolve(), "-t", target,
                 "--suite", "apps", "-k", "data", "--json"], cwd=tracker.ROOT, capture_output=True, timeout=210)
        if p.returncode != 1 or p.stderr:
            raise AssertionError(p)
        result = json.loads(p.stdout)
        blocked = [{"name": "bench/apps/data/data.qq", "reason": "missing dependency"}]
        if (result["blocked"] != {target + "/app runs": blocked} or result["clusters"] != {"missing dependency": 1}
                or result["gaps"][0]["name"] != "tomllib"):
            raise AssertionError(result)


def linux_inputs(root, qq):
    programs = tracker.direct_programs
    terminal = Path("tests/qq/signal_accept_terminal_linux.qq")
    connect = Path("tests/qq/signal_connect_timeout_linux.qq")
    for target in tracker.TARGETS:
        for path in (terminal, connect):
            if programs.runnable(path, target) != target.endswith("-linux"):
                raise AssertionError((path, target))
            if not programs.runnable(path.parent / "nested" / path.name, target):
                raise AssertionError(("namesake", path, target))
    if sys.platform == "linux":
        if qq:
            target = native_target()
            args = Namespace(bin=qq.resolve(), target=[target], std=tracker.ROOT / "std", wine=None,
                             suite=["tests"], dev=False, filter=[terminal.name, connect.name, "linux_maps.qq"])
            import test_linux_slab as slab

            with patch.object(slab, "started", wraps=slab.started) as started:
                result = tracker.analyze(args)
            limited = target in slab.SLAB_TARGETS and tracker.direct_runner(target, tracker.ROOT) == ()
            if started.call_count != int(limited):
                raise AssertionError((target, started.call_args_list))
            counts = {f"{target}/test program {key}": {"total": 3, "passed": 3} for key in ("builds", "runs")}
            if result["gaps"] or result["blocked"] or result["build_only"] or result["counts"] != counts:
                raise AssertionError(result)
        # A clean exit after READY can make Popen silently skip the signal.
        early = 'import sys\nprint("READY", flush=True)\nsys.stdin.buffer.read(1)'
        with programs.signals.started([sys.executable, "-c", early], stdin=PIPE, stderr=PIPE) as proc:
            proc.stdin.write(b"x")
            proc.stdin.flush()
            proc.wait(timeout=5)
            try:
                proc.send_signal(SIGINT)
            except programs.signals.OutputMismatch as error:
                if error.status != 0 or "before SIGINT" not in str(error):
                    raise
            else:
                raise AssertionError("accepted a clean exit before SIGINT")

        # Even a zero exit must keep both report streams clean.
        noise = 'import sys\nprint("extra-out")\nprint("extra-err", file=sys.stderr)'
        try:
            programs.exercise(terminal, "x86_64-linux", [sys.executable, "-c", noise], root)
        except RuntimeError as error:
            if "extra-out" not in str(error) or "extra-err" not in str(error):
                raise
        else:
            raise AssertionError("accepted extra signal output")
    # Neither extra bytes nor a clock reading outside the process lifetime are valid.
    for out in (b"249\n", b"0250\n", b"250\r\n", b"250\n\n", b"301\n"):
        try:
            programs.signals.connect_elapsed("control", 0, out, b"", 300)
        except RuntimeError:
            continue
        raise AssertionError(out)


def failed_children(root):
    def failed_child(name, code, cluster):
        command = [sys.executable, "-c", code]
        try:
            if name == "http":
                file, oracle = tracker.for_target(name, "x86_64-linux")
                path = Path("bench/apps/http") / file
                oracle(command, root)
            else:
                path = Path(f"tests/qq/{name}.qq")
                tracker.direct_programs.exercise(path, "x86_64-linux", command, root)
        except (RuntimeError, TimeoutError) as error:
            if tracker.runtime_failure(error, path) != cluster:
                raise AssertionError((cluster, error)) from error
            if cluster.startswith("trap/") and "qq trap 0x05" not in str(error):
                raise AssertionError("lost the final trap") from error
        else:
            raise AssertionError(f"accepted a failed {name} child")

    # Preserve the real exit and the end of stderr on both sides of the readiness handshake.
    trap = ('import signal, sys\n'
            'def fail(*args):\n'
            '    print("x" * 200 + "\\nqq trap 0x05", file=sys.stderr)\n'
            '    sys.exit(1)\n')
    for name in ("signal_linux", "http"):
        failed_child(name, trap + "fail()", "trap/0x05")
    ready = 'signal.signal(signal.SIGINT, fail)\nprint("READY", flush=True)\nsignal.pause()'
    failed_child("signal_linux", trap + ready, "trap/0x05")
    with patch("direct_linux.select.select", return_value=([], [], [])):
        failed_child("signal_linux", "import time\ntime.sleep(10)", "timeout")
    with patch("test_fs_exec_modes.command", return_value={"timed_out": True}):
        failed_child("fs_link_count", "", "timeout")


def reactor_inputs(root):
    import test_reactor

    if not test_reactor.reactor_tracer():
        return
    # A successful MOD elsewhere must not hide replacement of a live watch on either queue.
    child = root / "rearm"
    for replace in ("none", "poller", "runtime"):
        child.write_text(f"""#!{sys.executable}
import errno
import os
import select
def modify(queue, mask, name):
    if name == "{replace}":
        queue.unregister(fd)
        queue.register(fd, mask)
    else:
        queue.modify(fd, mask)

fd, writer = os.pipe()
poller = select.epoll()
poller.register(fd, select.EPOLLIN)
modify(poller, select.EPOLLOUT, "poller")
poller.unregister(fd)
os.close(fd)
fd, writer = os.pipe()
poller.register(fd, select.EPOLLIN)
poller.modify(fd, select.EPOLLIN | select.EPOLLOUT)
poller.modify(fd, select.EPOLLIN)
poller.unregister(fd)

runtime = select.epoll()
peers = [os.pipe()[0] for _ in range(3)]
for peer, mask in zip(peers, (select.EPOLLIN, select.EPOLLIN, select.EPOLLOUT)):
    runtime.register(peer, mask)
fd, writer = os.pipe()
runtime.register(fd, select.EPOLLIN)
# A failed deletion retires the queue after the three canceled peers close.
rebuild = False
for peer in peers:
    try:
        runtime.unregister(peer)
    except OSError as error:
        if error.errno != errno.EIO:
            raise
        rebuild = True
    os.close(peer)
if rebuild:
    runtime.close()
    runtime = select.epoll()
    runtime.register(fd, select.EPOLLIN)
else:
    modify(runtime, select.EPOLLIN, "runtime")
runtime.modify(fd, select.EPOLLOUT)
runtime.unregister(fd)
os.close(fd)
""")
        child.chmod(0o700)
        try:
            tracker.direct_programs.exercise(Path("tests/qq/reactor_update_linux.qq"), native_target(), [child], root)
        except AssertionError as error:
            if replace == "none" or "EPOLL_CTL_MOD" not in str(error):
                raise
        else:
            if replace != "none":
                raise AssertionError(f"{replace} replaced a live watch")


def entry_inputs(root, qq):
    target = native_target()
    fixtures = root / "tests" / "qq"
    fixtures.mkdir(parents=True)
    driver = fixtures / "driver.qq"
    driver.write_text('test "addition": assert(bridge.plus(1)==2)\n', encoding="utf-8")
    (fixtures / "bridge.qq").write_text("plus(x int) int: support.plus(x)\n", encoding="utf-8")
    (fixtures / "support.qq").write_text("plus(x int) int: x+1\npkg main() int: 29\n", encoding="utf-8")
    (fixtures / "generic.qq").write_text("main<T>(x T) T: x\n", encoding="utf-8")
    (fixtures / "method.qq").write_text("struct Item: x int\nItem.main() int: x\n", encoding="utf-8")
    (fixtures / "foreign.qq").write_text("extern main() int\n", encoding="utf-8")
    # A malformed flag must never suppress a standalone program, even on an empty selection.
    report = dict(total=0, passed=0, failed=0, target=target, release=True, verified_drivers=0)
    for bad in (None, 0, "false"):
        p = CompletedProcess([], 0, json.dumps(dict(report, has_main=bad)).encode(), b"")
        try:
            tracker.parse_tests(p, "bridge.qq", target, True)
        except ValueError:
            continue
        raise AssertionError(p)
    if not qq:
        return
    args = Namespace(bin=qq.resolve(), target=[target], std=tracker.ROOT / "std", wine=None, suite=["tests"],
                     dev=False, filter=["driver.qq", "bridge.qq", "generic.qq", "method.qq", "foreign.qq"])
    names = {f"tests/qq/{file}.qq" for file in ("driver", "bridge")}
    total = 1
    if sys.platform == "linux":
        # Both filenames read as café.qq in JSON. Only the requested file has a program entry.
        raw = fixtures / os.fsdecode(b"caf\xe9.qq")
        raw.write_bytes(b'main() int: 29\ntest "byte path": assert(true)\n')
        (fixtures / os.fsdecode(b"caf\xc3\xa9.qq")).write_bytes(b'main<T>(x T) T: x\ntest "other": assert(false)\n')
        path = raw.relative_to(root).as_posix()
        args.filter.append(path)
        names.add(path)
        total += 1
    with patch.object(tracker, "ROOT", root):
        result = tracker.analyze(args)
        # A project uses the build graph even when the test driver reports an entry flag.
        (root / "qq.toml").write_text('name="example"\nentry="tests/qq/driver.qq"\n', encoding="utf-8")
        project = tracker.analyze(args)
    counts = {target + "/tests": {"passed": total, "total": total},
              target + "/test program builds": {"passed": len(names), "total": len(names)},
              target + "/test program runs": {"passed": 0, "total": len(names)}}
    for run in (result, project):
        if (run["counts"] != counts or run["blocked"] or run["build_only"]
                or {g["name"] for g in run["gaps"] if "exit 29," in g["detail"]} != names):
            raise AssertionError(run)


def reject_edit(root, name, switch=None):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if switch:
        for target in switch:
            (path.parent / target).mkdir()
        path.symlink_to(switch[0], target_is_directory=True)
    else:
        path.write_bytes(b"")
    args = Namespace(bin=Path(sys.executable), wine=None, std=root / "std", dev=False,
                     target=["x86_64-linux"], suite=["tests"], filter=[])

    def change(_args, _report, _sources):
        if switch:
            path.unlink()
            path.symlink_to(switch[1], target_is_directory=True)
        else:
            path.write_bytes(b"\n")

    with patch.object(tracker, "ROOT", root), patch.object(tracker, "sweep", change), \
            patch.object(tracker, "direct_runner", return_value=()):
        try:
            tracker.analyze(args)
        except ValueError as error:
            if "source inventory changed during the run" not in str(error):
                raise AssertionError(f"{name}: {error}") from error
        else:
            raise AssertionError(f"accepted a change to {name}")


def compiler_inputs(root):
    src = root / "selfhost"
    src.mkdir()
    (src / "case.qq").write_bytes(b'test r##"title "# and "quotes"\nraw\\n"##: assert(false)\n')
    (src / "literal.qq").write_bytes(b'text() str: r##"quote "# test "decoy" text"##\n')
    # Without a runner every selected title appears in the blocked list.
    target = "x86_64-linux"
    report = tracker.Report("qq", root / "std", {target: None})
    args = Namespace(std=report.sdk, suite=["compiler-tests"], filter=[])
    with patch.object(tracker, "ROOT", root):
        sources = {}
        tracker.inventory(root, report.sdk, sources=sources)
        tracker.sweep(args, report, sources)
    cases = report.blocked.get(target + "/compiler-tests", [])
    if report.result()["clusters"] != {"missing runner": 1}:
        raise AssertionError(report.result())
    if [case["name"] for case in cases] != ['selfhost/case.qq / title "# and "quotes"\nraw\\n']:
        raise AssertionError(report.result())

    # A stale path must not select a nested fixture. Only files declaring compiler tests count.
    nested = src / "fixtures/selfhost/literal.qq"
    nested.parent.mkdir(parents=True)
    nested.write_bytes((src / "case.qq").read_bytes())
    sources["selfhost"].append(nested)
    args.filter = ["case.qq", "selfhost/case.qq", "./selfhost/case.qq"]
    with patch.object(tracker, "ROOT", root):
        overlap = tracker.Report("qq", report.sdk, {target: None})
        tracker.sweep(args, overlap, sources)
        if overlap.blocked != report.blocked:
            raise AssertionError(overlap.result())
        stale = ["missing.qq", "selfhost/literal.qq"]
        for terms, errors in ((stale, stale), ([""], ["empty filter"])):
            args.filter = ["case.qq", *terms]
            partial = tracker.Report("qq", report.sdk, {target: None})
            try:
                tracker.sweep(args, partial, sources)
            except ValueError as error:
                message = str(error)
                if (not all(t in message for t in errors) or "case.qq" in message
                        or partial.blocked or partial.counts):
                    raise AssertionError((error, partial.result())) from error
            else:
                raise AssertionError(f"accepted invalid compiler test filters {terms}")

    denied = src / "nested"
    denied.mkdir()
    hidden = denied / "hidden.QQ"
    hidden.write_bytes(b'test "hidden": assert(false)\n')
    scan = os.scandir

    def checked_scan(path):
        if Path(path) == denied:
            raise PermissionError(13, "cannot scan", str(path))
        return scan(path)

    with patch.object(os, "scandir", checked_scan):
        try:
            tracker.inventory(root, report.sdk)
        except PermissionError as error:
            if Path(error.filename) != denied:
                raise
        else:
            raise AssertionError("accepted a partial source inventory")
    # A Windows import can resolve to this file even though directory tests skip its suffix.
    with patch.object(direct_discovery, "normcase", ntpath.normcase):
        before = tracker.inventory(root, report.sdk, sources=sources)
        hidden.write_bytes(b"")
        if hidden in sources["selfhost"] or tracker.inventory(root, report.sdk) == before:
            raise AssertionError("selected a mixed-case test or missed its edit")


def ordinary_sources(root):
    # Directory discovery ignores links and special files, including a pipe named as source.
    tests = root / "tests"
    tests.mkdir(exist_ok=True)
    ordinary = tests / "ordinary.qq"
    ordinary.touch()
    alias, pipe = tests / os.fsdecode(b"alias-\xff.qq"), tests / "pipe.qq"
    alias.symlink_to(ordinary.name)
    os.mkfifo(pipe)
    read = Path.read_bytes
    sources = {}

    def regular_read(path):
        if path in (alias, pipe):
            raise AssertionError(f"opened a non-regular source: {path}")
        return read(path)

    with patch.object(Path, "read_bytes", regular_read):
        before = tracker.inventory(root, root / "std", sources=sources)
        alias.unlink()
        alias.symlink_to(alias.name)
        if sources["tests"] != [ordinary] or tracker.inventory(root, root / "std") == before:
            raise AssertionError("incorrect source selection or missed link retarget")
        moved = root / "elsewhere"
        tests.rename(moved)
        tests.symlink_to(moved, target_is_directory=True)
        sources.clear()
        tracker.inventory(root, root / "std", sources=sources)
        if sources.get("tests"):
            raise AssertionError("followed a linked test directory")


def ambiguous_titles(root, qq):
    source = root / "tests/names.qq"
    source.parent.mkdir(parents=True)
    source.write_bytes(b'test "\\xff": assert(false)\ntest "\xc3\xbf": assert(true)\n')
    target = native_target()
    # Before verification neither case ran. Preserve the shared failure without replaying either title.
    row = dict(file="tests/names.qq", name="\xff", ok=False)
    data = dict(total=2, passed=0, failed=2, cases=[row] * 2, target=target, release=True, verified_drivers=0)
    error = CompletedProcess([], 1, json.dumps(data).encode(), b"error[verify-output]: invalid store")
    report = tracker.Report("qq", root / "std", {target: ()})
    with patch.object(tracker, "ROOT", root), patch.object(tracker.subprocess, "run", return_value=error) as driver:
        tracker.run_tests(report, target, "tests", [source], {})
    if driver.call_count != 1 or report.result()["clusters"] != {"shared driver/verify-output/invalid store": 2}:
        raise AssertionError(report.result())
    if not qq:
        return
    # Two siblings share a JSON label. The first contains the longest candidate, leaving only "z" unique.
    source.write_bytes(source.read_bytes() + (
        b'test "a\\x80\\0z": assert(false)\ntest "a\\x80b": assert(true)\ntest "a\\xc2\\x80b": assert(true)\n'
        b'test "\\xff sample":\n x=args_len()\n print_u(1/(x-x))\n'
        b'test "sh\\0ared": assert(false)\ntest "shared": assert(true)\n'
    ))
    args = Namespace(bin=qq.resolve(), wine=None, std=tracker.ROOT / "std", dev=False,
                     target=[target], suite=["tests"], filter=[])
    previous = Path.cwd()
    os.chdir(root)
    try:
        with patch.object(tracker, "ROOT", root):
            result = tracker.analyze(args)
    finally:
        os.chdir(previous)
    ambiguous = "ambiguous test output"
    if (result["counts"] != {target + "/tests": {"total": 8, "passed": 4}}
            or [g["cluster"] for g in result["gaps"]] != [ambiguous, "trap/0x01", "trap/0x10", ambiguous]
            or any("In isolation:" in g["detail"] for g in result["gaps"])):
        raise AssertionError(result)
    title = "café!"
    if tracker.isolation_filter([(title, title.encode()), ("live", b"live")], title, True) != "caf":
        raise AssertionError("should prefer a filter independent of the Windows code page")


def parent_search_inputs():
    from contextlib import nullcontext
    from direct_host import OutputMismatch

    programs = tracker.direct_programs
    source = Path("tests/qq/fs_parent_search.qq")
    nested = source.parent / "nested" / source.name
    for target in tracker.TARGETS:
        if programs.runnable(source, target) != (target == "aarch64") or not programs.runnable(nested, target):
            raise AssertionError((source, target))
    inputs = ("parent", "link", "long", "/var/tmp/alias")
    command = ["runner", "program"]
    for status, out, err in ((0, b"opened\n", b""), (90, b"opened\n", b""),
                             (0, b"opened\n\n", b""), (0, b"opened\n", b"extra")):
        result = CompletedProcess(command, status, out, err)
        with (patch("direct_parent_search.paths", return_value=nullcontext(inputs)),
              patch("subprocess.run", return_value=result) as invoke):
            try:
                programs.exercise(source, "aarch64", command, tracker.ROOT)
            except OutputMismatch:
                if not status and out == b"opened\n" and not err:
                    raise
            else:
                if status or out != b"opened\n" or err:
                    raise AssertionError(result)
        if invoke.call_count != 1 or invoke.call_args.args[0] != [*command, *inputs]:
            raise AssertionError(invoke.call_args_list)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        entry_inputs(Path(tmp), args.qq)
        linux_inputs(Path(tmp), args.qq)
        if sys.platform == "linux":
            failed_children(Path(tmp))
            reactor_inputs(Path(tmp))
        runner_aliases()
        slab_inputs()
        platform_inputs(args.qq)
        compiler_inputs(Path(tmp))
        parent_search_inputs()
        ambiguous_titles(Path(tmp) / "same names", args.qq)
        for name in ("bench/test_reactor.py", "bench/stdlib_cases/fs_path_time.py",
                     "tools/direct_programs.py", "qq.toml", "src/helper.qq", "tests/qq.lock"):
            reject_edit(Path(tmp), name)
        nested = Path(tmp) / "nested"
        reject_edit(nested, "tests/app/qq.toml")
        reject_edit(nested, "sibling/src/lib.qq")
        if os.name == "posix":
            ordinary = Path(tmp) / "regular"
            ordinary.mkdir()
            ordinary_sources(ordinary)
            reject_edit(nested, "tests/app/active", ("first", "second"))
    print("PASS direct compiler test selection and runner input checks")


if __name__ == "__main__":
    main()
