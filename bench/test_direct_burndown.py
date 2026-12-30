#!/usr/bin/env python3
"""Keep incomplete runs, unchecked artifacts and host substitutions out of the pass count."""
import argparse
from functools import partial
import json
import os
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import direct_burndown as tracker
from test_verify_receipts import verified_receipt


def reports(work):
    source = work / "pair.qq"
    source.write_text('test "one": assert(true)\ntest "two": assert(true)\n', encoding="utf-8")
    path = Path(os.path.relpath(source, tracker.ROOT)).as_posix()
    one = dict(file=path, name="one", ok=True)
    two = dict(file=path, name="two", ok=False)
    report = tracker.Report("qq", work, {"riscv64-linux": ()})

    def payload(data, target="riscv64-linux", *, built=True):
        proof = dict(target=target, release=True, verified_drivers=int(built))
        if built:
            proof["backend_verified"] = True
        return json.dumps(proof | data).encode()

    def submit(rc, data, stderr=b"", *, built=True):
        response = CompletedProcess([], rc, payload(data, built=built), stderr)
        with patch.object(tracker.subprocess, "run", return_value=response):
            tracker.run_tests(report, "riscv64-linux", "tests", [source], {})

    submit(0, dict(total=2, passed=2, failed=0, cases=[one]))
    submit(0, dict(total=2, passed=2, failed=0, cases=[one, one]))
    submit(0, dict(total=1, passed=1, failed=0, cases=[one]))
    submit(0, dict(total=2, passed=1, failed=0, skipped=1, cases=[one, dict(two, skipped=True)]))
    valid = dict(total=2, passed=2, failed=0, cases=[one, dict(two, ok=True)])
    submit(1, valid)
    submit(0, valid, b"error[verify-output]: missing return")
    submit(0, dict(valid, target="x86_64-linux"))
    submit(0, dict(valid, backend_verified=False))
    submit(0, dict(valid, release=False))
    for offset in (4, 28):
        submit(1, dict(total=1, passed=0, failed=1, cases=[dict(two, name="<compile>")]),
               f"error[verify-output]: invalid store at offset 0x{offset:x}".encode(), built=False)
    blocked = dict(total=2, passed=0, failed=2, cases=[dict(one, ok=False), two])
    failures = {
        "riscv64-linux": b"backend does not support extern calls",
        "x86_64-windows": b"qq: cannot select a Windows DLL for 'dlopen', specify one provider with -l",
        "aarch64-linux": b"qemu-aarch64: Could not open '/lib/ld-linux-aarch64.so.1': No such file or directory",
    }
    for target, error in failures.items():
        report.targets[target] = ()
        compiled = target == "aarch64-linux"
        isolated = dict(total=1, passed=0, failed=1, cases=[two])
        responses = [
            CompletedProcess([], 1, payload(blocked, target, built=compiled), error),
            CompletedProcess([], 0, payload(dict(total=1, passed=1, failed=0, cases=[one]), target), b""),
            CompletedProcess([], 1, payload(isolated, target, built=compiled), error),
        ]
        with patch.object(tracker.subprocess, "run", side_effect=responses):
            tracker.run_tests(report, target, "tests", [source], {})
    result = report.result()
    if result["clusters"] != {
        "extern": 2, "shared driver/extern": 2, "missing loader": 1, "shared driver/missing loader": 1,
        "invalid test report": 12, "incomplete test report": 1, "skipped": 1, "verify-output/invalid store": 4,
    }:
        raise AssertionError(result)
    if result["counts"]["riscv64-linux/tests"] != {"passed": 4, "total": 24}:
        raise AssertionError(result)
    if [g["name"] for g in result["gaps"] if g["cluster"] == "incomplete test report"] != [path + " / two"]:
        raise AssertionError

    # A file-level failure is a single synthetic row even with many real cases.
    # A verified driver cannot use that convention to omit a user test.
    report = tracker.Report("qq", work, {"riscv64-linux": ()})
    for phase, built in (("<check>", False), ("<parse>", False), ("<check>", True), ("<other>", False)):
        rows = dict(total=1, passed=0, failed=1, cases=[dict(two, name=phase)])
        response = CompletedProcess([], 1, payload(rows, built=built), b"error[E130]: bad input")
        with patch.object(tracker.subprocess, "run", return_value=response):
            tracker.run_tests(report, "riscv64-linux", "tests", [source], {})
    if report.result()["clusters"] != {"diagnostic/E130": 4, "invalid test report": 4}:
        raise AssertionError(report.gaps)
    if [g["name"] for g in report.gaps] != [path + " / " + name for name in ("one", "two")] * 4:
        raise AssertionError

    # The same case totals can come from a compiler that never verified a driver.
    complete = json.loads(payload(valid))
    invalid = [{k: v for k, v in complete.items() if k != key}
               for key in ("target", "release", "verified_drivers", "backend_verified")]
    invalid.extend(dict(complete, verified_drivers=count) for count in (True, 2))
    invalid.append(json.loads(payload(valid, built=False)))
    for data in invalid:
        response = CompletedProcess([], 0, json.dumps(data).encode(), b"")
        try:
            tracker.parse_tests(response, path, "riscv64-linux", True)
        except ValueError:
            continue
        raise AssertionError(data)

    first = dict(total=1, passed=0, failed=1, cases=[dict(one, ok=False)])
    last = dict(total=1, passed=0, failed=1, cases=[two])
    # Keep the missing sibling separate from a child that prints a padded example.
    report = tracker.Report("qq", work, {"riscv64-linux": ()})
    submit(1, last, b"  qq trap 0x01\n")
    if report.result()["clusters"] != {"incomplete test report": 1, "test failure": 1}:
        raise AssertionError(report.gaps)

    # A diagnostic can come from a child, the failed driver or a test name
    # quoted by a timeout exception. Only a failed driver owns this one.
    report = tracker.Report("qq", work, {"riscv64-linux": ()})
    diagnostic = b"error[verify-output]: invalid store at offset 0x8"
    timeout = TimeoutExpired(["qq", "test", diagnostic.decode()], 120)
    quoted = b"qq trap 0x05 (bounds)   \n"
    trace = b"qq trap 0x10 (div0)\n  in main (a sample (test).qq:14)\n"
    responses = [
        CompletedProcess([], 1, b'{"total":2}', diagnostic),
        CompletedProcess([], 1, b"", diagnostic),
        timeout,
        CompletedProcess([], 1, payload(blocked), b"qq trap 0x01"),
        timeout,
        CompletedProcess([], 1, payload(last), b"qq trap 0x05"),
        CompletedProcess([], 1, payload(blocked), quoted + trace),
        CompletedProcess([], 1, payload(first), quoted),
        CompletedProcess([], 1, payload(last), trace),
    ]
    with patch.object(tracker.subprocess, "run", side_effect=responses):
        tracker.run_tests(report, "riscv64-linux", "tests", [source] * 5, {})
    if report.result()["clusters"] != {
        "invalid test report": 2, "verify-output/invalid store": 2, "timeout": 2,
        "isolation timeout": 1, "trap/0x05": 1, "test failure": 1, "trap/0x10": 1,
    }:
        raise AssertionError(report.result())

    # A failed file build ran no children. Replays can fail for unrelated
    # reasons, but each row must still explain why the shared driver failed.
    report = tracker.Report("qq", work, {"riscv64-linux": ()})
    other = b"error[verify-output]: invalid store at offset 0x20"
    responses = [
        CompletedProcess([], 1, payload(blocked, built=False), b"a" * 810 + b"\n" + diagnostic),
        CompletedProcess([], 1, payload(first), b"b" * 810 + b"\nqq trap 0x01"),
        CompletedProcess([], 1, payload(last, built=False), other),
        CompletedProcess([], 1, payload(blocked, built=False), b"cannot emit driver"),
        timeout,
        CompletedProcess([], 0, payload(dict(total=1, passed=1, failed=0, cases=[dict(two, ok=True)])), b""),
    ]
    with patch.object(tracker.subprocess, "run", side_effect=responses):
        tracker.run_tests(report, "riscv64-linux", "tests", [source] * 2, {})
    if report.result()["clusters"] != {
        "shared driver/verify-output/invalid store": 2, "shared driver/build": 2,
    }:
        raise AssertionError(report.result())
    if report.counts["riscv64-linux/tests"] != {"total": 4, "passed": 0}:
        raise AssertionError
    for gap, original, isolated in zip(report.gaps, [diagnostic.decode()] * 2 + ["cannot emit driver"] * 2,
                                       ["qq trap 0x01", other.decode(), "timed out", "In isolation: passed"]):
        if not (original in gap["detail"] and isolated in gap["detail"] and len(gap["detail"]) <= 800):
            raise AssertionError(gap)

    # A repeated title may be missing. Swapped names must never move a failure to another test.
    source.write_bytes(b'test "one": assert(true)\ntest "one": assert(true)\ntest "two": assert(false)\n')
    report = tracker.Report("qq", work, {"riscv64-linux": ()})
    for prefix in ([], [one]):
        counts = dict(total=2 + len(prefix), passed=1 + len(prefix), failed=1)
        submit(1, dict(counts, cases=[*prefix, one, two]))
        submit(1, dict(counts, cases=[*prefix, dict(one, name="two"), dict(two, name="one")]))
    if report.result()["clusters"] != {"test failure": 2, "incomplete test report": 1, "invalid test report": 6}:
        raise AssertionError(report.result())

    source.write_text(r'test "one \"\x74wo\" \01\v\f": assert(f"{"test"}"=="test")' + "\n"
                      'test "byte": assert(f"{\\"\x01\\"}"=="\x01")\n'
                      'test "nested": assert(f"{f"{"{"}"}"=="{")\n'
                      r'test "raw": assert(f"{r"end\"}"=="end\\")' + "\n"
                      'test "note": assert(f"{1 // }" test "phantom"\n }"=="1")\n'
                      '// test "comment"\ntest r"two\nraw": assert(true)\n', encoding="utf-8")
    expected = ('one "two" \x001\v\f', "byte", "nested", "raw", "note", "two\nraw")
    if tracker.declared_tests(source) != dict.fromkeys(expected, 1):
        raise AssertionError


def artifacts(work):
    target = "x86_64-linux"
    report = tracker.Report("qq", work, {target: ()})
    payload = b"\x7fELF\x02\x01\x01".ljust(18, b"\0") + b"\x3e\0" + bytes(44)
    receipt = verified_receipt(payload, target, True)

    def rejected(requested, **changes):
        def compile_driver(cmd, **kwargs):
            Path(cmd[cmd.index("-o") + 1]).write_bytes(payload)
            return CompletedProcess(cmd, 0, json.dumps(receipt | changes).encode(), b"")

        with patch.object(tracker.subprocess, "run", side_effect=compile_driver):
            if tracker.build(report, requested, "app builds", "main.qq", work, {}) is not None:
                raise AssertionError

    rejected(target, target="aarch64")
    rejected(target, backend_verified=False)
    rejected(target, artifact_sha256="0" * 64)
    rejected(target, artifact_bytes=float(len(payload)))
    rejected(target, verified_instructions=0)
    rejected(target, verified_functions=True)
    # The receipt and file digest agree, but the actual driver is still x86-64.
    rejected("riscv64-linux", target="riscv64-linux")
    if report.result()["clusters"] != {"build": 7}:
        raise AssertionError(report.result())


def profiles(work):
    # A Darwin profile with externs normally disappears on Linux. Explicit target
    # selection must keep it, even when the runner prefix is the empty tuple.
    report = tracker.Report("qq", work, {"aarch64": (), "riscv64-linux": ("qemu-riscv64",)})
    sample = tracker.matrix.Case("control", "ffi", "run", "pass", "main(): return", requires_extern=True)
    mixed = tracker.matrix.Case("mixed", "runtime", "run", "pass", "main(): return",
                                profiles=tracker.matrix.ALL_RT_INTERP_PROFILES)

    def compile_or_run(cmd, *args, **kwargs):
        if cmd[1:2] != ["build"]:
            return CompletedProcess(cmd, 0, "", "")
        target = cmd[3]
        header = (b"\xcf\xfa\xed\xfe\x0c\0\0\1" + bytes(4) + b"\2\0\0\0" if target == "aarch64"
                  else b"\x7fELF\2\1\1".ljust(18, b"\0") + b"\xf3\0")
        data = header.ljust(64, b"\0")
        Path(cmd[-2]).write_bytes(data)
        receipt = verified_receipt(data, target, "--release" in cmd)
        return CompletedProcess(cmd, 0, json.dumps(receipt), "")

    with patch("safety_matrix_eval._run_cmd", side_effect=compile_or_run) as run:
        tracker.run_matrix(report, [mixed], {}, str(work))
    commands = [call.args[0] for call in run.call_args_list]
    # A single interpreter control is shared by every direct target.
    if commands.pop(0)[:-1] != ["qq", "run", "-t", "interp"]:
        raise AssertionError
    if report.counts["interp/safety"] != {"passed": 1, "total": 1}:
        raise AssertionError
    if len(commands) != 8:
        raise AssertionError(commands)
    for index, name in enumerate(report.targets):
        for mode, flags in enumerate(([], ["--release"])):
            start = 4 * index + 2 * mode
            build, execute = commands[start:start + 2]
            expected = ["qq", "build", "-t", name, "--verify-output", *flags, "--receipt", "-"]
            if build[:build.index("-o")] != expected:
                raise AssertionError(build)
            if execute != [*report.targets[name], build[-2]]:
                raise AssertionError(execute)
    if report.gaps:
        raise AssertionError(report.gaps)

    # A build has no test output mixed into its diagnostics. Never execute an
    # artifact when the compiler reports that verification failed.
    error = "error[verify-output]: missing return at offset 0x4"
    with patch("safety_matrix_eval._run_cmd", return_value=CompletedProcess([], 0, "", error)) as run:
        tracker.run_matrix(report, [sample], {}, str(work / "failed"))
    if report.result()["clusters"] != {"verify-output/missing return": 4}:
        raise AssertionError(report.result())
    if not (len(run.call_args_list) == 4 and all(c.args[0][1] == "build" for c in run.call_args_list)):
        raise AssertionError

    report = tracker.Report("qq", work, {"riscv64-linux": ()})
    responses = [
        CompletedProcess([], 0, "{}", ""),
        CompletedProcess([], 1, "", "compiler failed"),
        CompletedProcess([], 1, "", "timeout.qq: error[E122]"),
        CompletedProcess([], 1, "", "backend does not support extern calls"),
        TimeoutExpired(["qq", "build"], 25),
        CompletedProcess([], 1, "", "error[verify-output]: missing branch at offset 0x2"),
    ]
    with patch("safety_matrix_eval._run_cmd", side_effect=responses):
        for i in range(3):
            tracker.run_matrix(report, [sample], {}, str(work / f"phase-{i}"))
    if report.result()["clusters"] != {
        "invalid build receipt": 1, "build": 1, "diagnostic/E122": 1, "extern": 1, "timeout": 1,
        "verify-output/missing branch": 1,
    }:
        raise AssertionError(report.result())

    # Repeating or quoting one error must not cover a missing second diagnostic.
    code = "f(a,b,c uint) uint: a+b+c\nmain(): _=f(c=1)\n"
    first = "main.qq:2:11: error[E111]: missing required argument 'a'\n"
    second = first.replace("'a'", "'b'")
    result = tracker.Report("qq", work, {"x86_64-linux": ()})
    for name, other in (("same", first), ("quoted", "   2 | " + second), ("different", second)):
        case = tracker.matrix.Case(name, "cap", "check", "err:E111", code, min_count=2)
        with patch("safety_matrix_eval._run_cmd", return_value=CompletedProcess([], 1, "", first + other)):
            tracker.run_matrix(result, [case], {}, str(work))
    if [(g["name"], g["cluster"]) for g in result.gaps] != [("same", "diagnostic/E111"), ("quoted", "diagnostic/E111")]:
        raise AssertionError(result.result())


def unavailable(work):
    source = work / "blocked.qq"
    source.write_text('test "first": assert(true)\ntest "second": assert(true)\n', encoding="utf-8")
    missing = tracker.Report("qq", work, {"aarch64": None})
    wine = tracker.Report("qq", work, {tracker.WINDOWS: ("wine",)}, drive=work)
    case = tracker.matrix.Case("control", "ffi", "run", "pass", "main(): return")
    with patch.object(tracker.subprocess, "run", side_effect=AssertionError("host substitution")):
        tracker.run_tests(missing, "aarch64", "std", [source], {})
        tracker.run_matrix(missing, [case], {}, str(work))
        tracker.run_tests(wine, tracker.WINDOWS, "std", [source], {})
    if not (not missing.counts and not wine.counts):
        raise AssertionError
    if not (len(missing.blocked["aarch64/std"]) == len(missing.blocked["aarch64/safety"]) == 2):
        raise AssertionError
    if [r["reason"] for r in wine.blocked[tracker.WINDOWS + "/std"]] != ["test compiler build failed"] * 2:
        raise AssertionError


def wine_cleanup(work):
    if os.name == "nt":
        return
    (work / "drive_c").mkdir()
    (work / "dosdevices").mkdir()
    (work / "dosdevices/z:").symlink_to("/")
    # Losing a command helper must fail the sweep without erasing hundreds of results.
    target = tracker.WINDOWS
    args = argparse.Namespace(bin=Path(sys.executable), wine=Path(sys.executable),
                              std=work, target=[target], dev=False, suite=["tests"], filter=[])

    def finished(args, report, sources):
        if report.drive != work / "drive_c":
            raise AssertionError
        report.record(target, "tests", "already ran")

    with patch.dict(os.environ, WINEPREFIX=str(work)), patch.object(tracker, "sweep", finished), \
            patch.object(tracker.subprocess, "run", return_value=CompletedProcess([], 0)), \
            patch.object(tracker.subprocess, "Popen") as launch:
        proc = launch.return_value
        proc.poll.return_value = None
        proc.wait.side_effect = [TimeoutExpired(["cmd"], 10), 0]
        result = tracker.analyze(args)
        proc.kill.assert_called_once()
        if result["clusters"] != {"wine helper": 1}:
            raise AssertionError(result)
        if result["counts"][target + "/tests"] != {"passed": 1, "total": 1}:
            raise AssertionError(result)


def source_change(work):
    # A file can gain a new test while a long sweep runs, with an unchanged compiler.
    path = work / "tests" / "local.qq"
    path.parent.mkdir(exist_ok=True)
    path.write_text('test "before": assert(true)\n', encoding="utf-8")
    args = argparse.Namespace(bin=Path(sys.executable), wine=None, std=work / "std", dev=False,
                              target=["x86_64-linux"], suite=["tests"], filter=[])

    def change(args, report, sources):
        path.write_text('test "after": assert(true)\n', encoding="utf-8")

    with patch.object(tracker, "ROOT", work), patch.object(tracker, "sweep", change), \
            patch.object(tracker, "direct_runner", return_value=()):
        try:
            tracker.analyze(args)
        except ValueError as error:
            if not ("source inventory changed" in str(error)):
                raise AssertionError(error)
        else:
            raise AssertionError("accepted a change of test sources")


def cross_prefix(work):
    if os.name != "posix":
        return
    target = "riscv64-linux"
    qemu = tracker.direct_qemu
    # Real driver arguments can include spaces and an empty selector.
    root = work / "cross root"
    root.mkdir()
    emulator = root / "record"
    emulator.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\nexit 27\n', encoding="utf-8")
    emulator.chmod(0o700)
    targets = {target: (str(emulator),), "x86_64-linux": ()}
    roots = qemu.sysroots(targets, [f"{target}={root}"])
    binary = root / "program"
    with qemu.drivers(targets, roots) as (runners, directory):
        if runners["x86_64-linux"] != ():
            raise AssertionError
        for kind in (1, 3):
            image = bytearray(208)
            image[:6] = b"\x7fELF\x02\x01"
            image[32], image[54], image[56], image[144] = 80, 64, 2, kind
            binary.write_bytes(image)
            args = [str(binary), "", "a b"]
            expected = (["-L", str(root.resolve())] if kind == 3 else []) + args
            # Exercise both the test driver's PATH search and direct program invocation.
            for command in (["qemu-riscv64"], runners[target]):
                p = tracker.subprocess.run([*command, *args], env={"PATH": directory}, capture_output=True,
                                           text=True, timeout=10)
                if (p.returncode, p.stdout.splitlines(), p.stderr) != (27, expected, ""):
                    raise AssertionError(p)
    if Path(directory).exists():
        raise AssertionError


def http_contract(work):
    _, oracle = tracker.for_target("http", "x86_64-linux")
    server = 'import sys, time\nprint("PORT 1234" + sys.argv[1], flush=True)\ntime.sleep(60)'
    with patch("tools.direct_apps.contract", autospec=True) as contract:
        oracle([sys.executable, "-c", server], work)
    if contract.call_args_list != [((port,), {"qq_checks": True}) for port in (12341, 12342)]:
        raise AssertionError(contract.call_args_list)


def smoke(qq, work):
    source = work / "entry.qq"
    for declaration in ("fn!main()", "pub fn!main()", "x() int {0} main()"):
        source.write_text(declaration + " int: 23", encoding="utf-8")
        if not tracker.has_main(qq, source, os.environ):
            raise AssertionError
    source.write_text('test "actual": assert(f"{"main()"}"=="main()")', encoding="utf-8")
    if tracker.has_main(qq, source, os.environ):
        raise AssertionError

    # Each child shares its output stream with all other children and the compiler.
    source.write_text('const N=1test "legend": puts("error[verify-output]: bad branch at offset 0x4")\n'
                      'test "works": assert(N==1)\n', encoding="utf-8")
    target = "x86_64-linux"
    report = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
    tracker.run_tests(report, target, "tests", [source], os.environ)
    if report.counts[target + "/tests"] != {"total": 2, "passed": 2}:
        raise AssertionError(report.result())
    source.write_text(source.read_text(encoding="utf-8") + 'test "failed assertion": assert(false)\n'
                      'test "out of bounds":\n a byte[2]=[1,2]\n print_u(a[args_len()+2] as uint)\n'
                      'test "division":\n x=args_len()\n print_u(9/(x-x))\n', encoding="utf-8")
    tracker.run_tests(report, target, "tests", [source], os.environ)
    if report.result()["clusters"] != {"trap/0x01": 1, "trap/0x05": 1, "trap/0x10": 1}:
        raise AssertionError(report.result())

    if any(gap["detail"].count("qq trap") != 1 for gap in report.gaps):
        raise AssertionError(report.gaps)
    source.write_text('test "quoted":\n puts("error[verify-output]: bad branch")\n puts("' + "z" * 860 +
                      '")\n puts("timeout")\n assert(false)\n'
                      'test "message":\n eputs("not a qq trap 0x05")\n exit(7)\n'
                      'test "sample":\n puts("error[verify-output]: sample")\n exit(7)\n', encoding="utf-8")
    noisy = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
    tracker.run_tests(noisy, target, "tests", [source], os.environ)
    expected = {"trap/0x01": 1, "test failure": 2}
    if noisy.result()["clusters"] != expected or "qq trap 0x01" not in noisy.gaps[0]["detail"]:
        raise AssertionError(noisy.result())

    # Quoted diagnostics and a non-trap exit must not outrank the real runtime trap.
    loud = 'main() uses io:\n puts("error[verify-output]: sample")\n puts("timeout")\n'
    code = loud + ' eputs("qq trap 0x05")\n assert(false)\n'
    missing = loud + ' puts("qq trap 0x05")\n'
    wrong_exit = loud + ' eputs("qq trap 0x05")\n exit(7)\n'
    quoted = loud + ' eputs("qq trap 0x05")\n eputs("not a qq trap 0x05")\n exit(1)\n'
    decimal = loud + ' eputs("qq trap 5")\n exit(1)\n'
    carriage = loud + ' eputs("example\\rqq trap 0x05")\n exit(1)\n'
    short_hex = loud + ' eputs("qq trap 0x5")\n exit(1)\n'
    raw = loud + ' puts("\\x80")\n eputs("\\xff")\n assert(false)\n'
    trailing = loud + ' eputs("qq trap 0x05 (bounds) at demo.qq:1 trailing")\n exit(1)\n'
    loader = "qemu-aarch64: Could not open '/lib/ld-linux.so': No such file or directory"
    example = loud + f' eputs("{loader}")\n exit(7)\n'
    oracle = partial(tracker.direct_programs.exercise, source, target)
    programs = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
    for text in (code, missing, wrong_exit, quoted, short_hex, carriage):
        source.write_text(text, encoding="utf-8")
        tracker.run_binary(programs, target, "program", str(source), oracle, os.environ)
    if programs.result()["clusters"] != {"trap/0x01": 1, "output/entry": 5}:
        raise AssertionError(programs.result())
    matrix = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
    fixtures = (
        ("unexpected", "pass", code, "trap/0x01"),
        ("wrong", "trap:0x05", code, "trap/0x01"),
        ("matched", "trap:0x01", code, ""),
        ("raw", "trap:0x01", raw, ""),
        ("carriage", "trap:0x05", carriage, "safety runtime"),
        ("short_hex", "trap:0x05", short_hex, "safety runtime"),
        ("missing", "trap:0x05", missing, "safety runtime"),
        ("quoted", "trap:0x05", quoted, "safety runtime"),
        ("decimal", "trap:0x05", decimal, "safety runtime"),
        ("trailing", "trap:0x05", trailing, "safety runtime"),
        ("wrong_exit", "trap:0x05", wrong_exit, "trap exit status"),
        ("exit", "pass", wrong_exit, "safety runtime"),
        ("loader_example", "pass", example, "safety runtime"),
    )
    cases = [tracker.matrix.Case(name, "runtime", "run", want, text, tracker.matrix.ALL_RT_INTERP_PROFILES)
             for name, want, text, _ in fixtures]
    tracker.run_matrix(matrix, cases, os.environ, str(work))
    expected = [(kind, name + suffix, cluster) for name, _, _, cluster in fixtures if cluster
                for kind, suffix in (("interp", ""), (target, " / dev"), (target, " / --release"))]
    if [(g["target"], g["name"], g["cluster"]) for g in matrix.gaps] != expected:
        raise AssertionError(matrix.result())

    trace = "qq trap 0x01 (assert)\r\n" + "  in f (demo (test).qq:3)\r\n" * 64 + "  ... (stack truncated)\r\n"
    if tracker.matrix._parse_trap(trace) != 1 or tracker.matrix._parse_trap(trace + "example\n") is not None:
        raise AssertionError("only a final stack trace explains a runtime trap")

    # Filtering for "short" also selects "shorter". The first assertion
    # belongs only to the latter and cannot explain both failures.
    source.write_text('test "shorter": assert(false)\ntest "short":\n x=args_len()\n print_u(1/(x-x))\n',
                      encoding="utf-8")
    mixed = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
    tracker.run_tests(mixed, target, "tests", [source], os.environ)
    if mixed.result()["clusters"] != {"ambiguous test output": 1, "trap/0x01": 1}:
        raise AssertionError(mixed.result())

    fixtures = work / "tests" / "qq"
    fixtures.mkdir(parents=True)
    for name, body, detail in (("fs_range_lock", 'puts("extra")', "extra"),
                               ("fs_file_lock_interp", 'puts("guest deadline ok")\n eputs("extra")', "extra"),
                               ("fs_file_lock_interp", 'puts("guest deadline ok\\r")', r"\r"),
                               ("fs_link_count", 'puts("linked\\r")', r"\r")):
        fixture = fixtures / f"{name}.qq"
        fixture.write_text(f"main() uses io:\n {body}\n", encoding="utf-8")
        locks = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
        with patch.object(tracker, "ROOT", work):
            tracker.run_programs(locks, target, [fixture], os.environ)
        gap, = locks.gaps
        if (gap["suite"] != "test program runs" or gap["name"] != fixture.relative_to(work).as_posix()
                or "exit 0" not in gap["detail"] or detail not in gap["detail"]):
            raise AssertionError(gap)

    # Only the root fixture requires the wasm thread stub. A namesake elsewhere
    # must run and expose its nonzero exit instead of becoming a build-only pass.
    nested = fixtures / "nested" / "wasm_par_start.qq"
    nested.parent.mkdir(parents=True)
    nested.write_text("main() int: 19\n", encoding="utf-8")
    programs = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
    with patch.object(tracker, "ROOT", work):
        tracker.run_programs(programs, target, [nested], os.environ)
    if programs.build_only or len(programs.gaps) != 1 or "exit 19" not in programs.gaps[0]["detail"]:
        raise AssertionError(programs.gaps)

    # Mix reported paths and short filters. A successful run must account for both.
    driver = "selfhost/src/verify_mc_x64_cmov_test.qq"
    args = argparse.Namespace(bin=qq.resolve(), target=[target], std=tracker.ROOT / "std", wine=None,
                              suite=["tests", "compiler-tests"], dev=False,
                              filter=["tests/qq/drop_live_cleanup_order.qq", "numeric_runtime_edges.qq",
                                      "fs_range_lock.qq", "net_udp_cancel_linux.qq", driver])
    result = tracker.analyze(args)
    count = sum(tracker.declared_tests(tracker.ROOT / driver).values())
    if not count or result["gaps"] or result["blocked"]:
        raise AssertionError(result)
    if result["inventory_sha256"] != tracker.inventory(tracker.ROOT, args.std):
        raise AssertionError
    if result["counts"] != {
        target + "/" + key: {"passed": n, "total": n}
        for key, n in (("tests", 1), ("test program builds", 3), ("test program runs", 3), ("compiler-tests", count))
    }:
        raise AssertionError(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        reports(Path(tmp))
        artifacts(Path(tmp))
        profiles(Path(tmp))
        http_contract(Path(tmp))
        unavailable(Path(tmp))
        wine_cleanup(Path(tmp))
        cross_prefix(Path(tmp))
        source_change(Path(tmp))
        if args.qq:
            smoke(args.qq.resolve(), Path(tmp))
    print("PASS direct coverage accounting and explicit runtime targets")
