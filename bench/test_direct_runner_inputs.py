#!/usr/bin/env python3
"""Check direct test discovery and reject inputs that change during a sweep."""

from argparse import ArgumentParser, Namespace
import json
import os
from pathlib import Path
from subprocess import CompletedProcess, run
import sys
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import direct_burndown as tracker


def native_target():
    return next((t for t in tracker.TARGETS if tracker.direct_runner(t, tracker.ROOT) == ()), "x86_64-linux")


def platform_inputs(qq):
    fixture = Path("tests/qq/net_udp_darwin_abi.qq")
    nested = fixture.parent / "nested" / fixture.name
    for target in tracker.TARGETS:
        if (tracker.direct_programs.runnable(fixture, target) != (target == "aarch64")
                or not tracker.direct_programs.runnable(nested, target)):
            raise AssertionError((fixture, target))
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


def signal_inputs(root, qq):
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
                             suite=["tests"], dev=False, filter=[terminal.name, connect.name])
            result = tracker.analyze(args)
            counts = {f"{target}/test program {key}": {"total": 2, "passed": 2} for key in ("builds", "runs")}
            if result["gaps"] or result["blocked"] or result["build_only"] or result["counts"] != counts:
                raise AssertionError(result)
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
    with patch.object(tracker, "ROOT", root):
        result = tracker.analyze(args)
        # A project uses the build graph even when the test driver reports an entry flag.
        (root / "qq.toml").write_text('name="example"\nentry="tests/qq/driver.qq"\n', encoding="utf-8")
        project = tracker.analyze(args)
    counts = {target + "/tests": {"passed": 1, "total": 1},
              target + "/test program builds": {"passed": 2, "total": 2},
              target + "/test program runs": {"passed": 0, "total": 2}}
    names = {f"tests/qq/{file}.qq" for file in ("driver", "bridge")}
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

    def change(_args, _report):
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
        tracker.sweep(args, report)
    cases = report.blocked.get(target + "/compiler-tests", [])
    if report.result()["clusters"] != {"missing runner": 1}:
        raise AssertionError(report.result())
    if [case["name"] for case in cases] != ['selfhost/case.qq / title "# and "quotes"\nraw\\n']:
        raise AssertionError(report.result())


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        entry_inputs(Path(tmp), args.qq)
        signal_inputs(Path(tmp), args.qq)
        platform_inputs(args.qq)
        compiler_inputs(Path(tmp))
        for name in ("bench/test_reactor.py", "bench/stdlib_cases/fs_path_time.py",
                     "tools/direct_programs.py", "qq.toml", "src/helper.qq", "tests/qq.lock"):
            reject_edit(Path(tmp), name)
        nested = Path(tmp) / "nested"
        reject_edit(nested, "tests/app/qq.toml")
        reject_edit(nested, "sibling/src/lib.qq")
        if os.name == "posix":
            reject_edit(nested, "tests/app/active", ("first", "second"))
    print("PASS direct compiler test selection and runner input checks")


if __name__ == "__main__":
    main()
