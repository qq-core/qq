#!/usr/bin/env python3
"""Keep incomplete runs, unchecked artifacts and host substitutions out of the pass count."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import direct_burndown as tracker


def reports(work):
    source = work / "pair.qq"
    source.write_text('test "one": assert(true)\ntest "two": assert(true)\n', encoding="utf-8")
    path = Path(os.path.relpath(source, tracker.ROOT)).as_posix()
    one = dict(file=path, name="one", ok=True)
    two = dict(file=path, name="two", ok=False)
    report = tracker.Report("qq", work, {"riscv64-linux": ()})

    def submit(rc, data, stderr=b""):
        response = CompletedProcess([], rc, json.dumps(data).encode(), stderr)
        with patch.object(tracker.subprocess, "run", return_value=response):
            tracker.run_tests(report, "riscv64-linux", "tests", [source], {})

    submit(0, dict(total=2, passed=2, failed=0, cases=[one]))
    submit(0, dict(total=2, passed=2, failed=0, cases=[one, one]))
    submit(0, dict(total=1, passed=1, failed=0, cases=[one]))
    submit(0, dict(total=2, passed=1, failed=0, skipped=1, cases=[one, dict(two, skipped=True)]))
    submit(1, dict(total=2, passed=2, failed=0, cases=[one, dict(two, ok=True)]))
    valid = dict(total=2, passed=2, failed=0, cases=[one, dict(two, ok=True)])
    submit(0, valid, b"error[verify-output]: missing return")
    submit(0, dict(valid, target="x86_64-linux"))
    submit(0, dict(valid, backend_verified=False))
    submit(0, dict(valid, release=False))
    for offset in (4, 28):
        detail = f"error[verify-output]: invalid store at offset 0x{offset:x}"
        submit(1, dict(total=2, passed=1, failed=1, cases=[one, dict(two, detail=detail)]))
    blocked = dict(total=2, passed=0, failed=2, cases=[dict(one, ok=False), two])
    failures = {
        "riscv64-linux": b"backend does not support extern calls",
        "x86_64-windows": b"qq: cannot select a Windows DLL for 'dlopen', specify one provider with -l",
        "aarch64-linux": b"qemu-aarch64: Could not open '/lib/ld-linux-aarch64.so.1': No such file or directory",
    }
    for target, error in failures.items():
        report.targets[target] = ()
        responses = [
            CompletedProcess([], 1, json.dumps(blocked).encode(), error),
            CompletedProcess([], 0, json.dumps(dict(total=1, passed=1, failed=0, cases=[one])).encode(), b""),
            CompletedProcess([], 1, json.dumps(dict(total=1, passed=0, failed=1, cases=[two])).encode(), error),
        ]
        with patch.object(tracker.subprocess, "run", side_effect=responses):
            tracker.run_tests(report, target, "tests", [source], {})
    result = report.result()
    assert result["clusters"] == {
        "extern": 2, "shared driver/extern": 2,
        "missing loader": 1, "shared driver/missing loader": 1,
        "invalid test report": 12,
        "incomplete test report": 1, "skipped": 1, "verify-output/invalid store": 2,
    }, result
    assert result["counts"]["riscv64-linux/tests"] == {"passed": 6, "total": 24}, result
    assert [g["name"] for g in result["gaps"] if g["cluster"] == "incomplete test report"] == [path + " / two"]

    # A diagnostic can come from a child, the failed driver or a test name
    # quoted by a timeout exception. Only a failed driver owns this one.
    report = tracker.Report("qq", work, {"riscv64-linux": ()})
    diagnostic = b"error[verify-output]: invalid store at offset 0x8"
    timeout = TimeoutExpired(["qq", "test", diagnostic.decode()], 120)
    responses = [
        CompletedProcess([], 1, b'{"total":2}', diagnostic),
        CompletedProcess([], 1, b"", diagnostic),
        timeout,
        CompletedProcess([], 1, json.dumps(blocked).encode(), b"qq trap 0x01"),
        timeout,
        CompletedProcess([], 1, json.dumps(dict(total=1, passed=0, failed=1, cases=[two])).encode(), b"qq trap 0x05"),
    ]
    with patch.object(tracker.subprocess, "run", side_effect=responses):
        tracker.run_tests(report, "riscv64-linux", "tests", [source] * 4, {})
    assert report.result()["clusters"] == {
        "invalid test report": 2, "verify-output/invalid store": 2, "timeout": 2,
        "isolation timeout": 1, "trap/0x05": 1,
    }, report.result()

    source.write_text(r'test "one \"\x74wo\" \01": assert(true)' + "\n", encoding="utf-8")
    assert tracker.declared_tests(source) == {'one "two" \x001': 1}

    source.write_text('test "actual": assert(f"{"test"}"=="test")\n'
                      '// test "comment"\ntest r"two\nraw": assert(true)\n', encoding="utf-8")
    assert tracker.declared_tests(source) == {"actual": 1, "two\nraw": 1}


def artifacts(work):
    target = "x86_64-linux"
    report = tracker.Report("qq", work, {target: ()})
    payload = b"\x7fELF\x02\x01\x01".ljust(18, b"\0") + b"\x3e\0" + bytes(44)
    receipt = dict(target=target, backend_verified=True, release=True, artifact_bytes=len(payload),
                   verified_functions=1, verified_instructions=1,
                   artifact_sha256=hashlib.sha256(payload).hexdigest())
    def rejected(requested, **changes):
        def compile_driver(cmd, **kwargs):
            Path(cmd[cmd.index("-o") + 1]).write_bytes(payload)
            return CompletedProcess(cmd, 0, json.dumps(receipt | changes).encode(), b"")

        with patch.object(tracker.subprocess, "run", side_effect=compile_driver):
            assert tracker.build(report, requested, "app builds", "main.qq", work, {}) is None

    rejected(target, target="aarch64")
    rejected(target, backend_verified=False)
    rejected(target, artifact_sha256="0" * 64)
    rejected(target, artifact_bytes=float(len(payload)))
    rejected(target, verified_instructions=0)
    rejected(target, verified_functions=True)
    # The receipt and file digest agree, but the actual driver is still x86-64.
    rejected("riscv64-linux", target="riscv64-linux")
    assert report.result()["clusters"] == {"build": 7}, report.result()


def profiles(work):
    # A Darwin profile with externs normally disappears on Linux. Explicit target
    # selection must keep it, even when the runner prefix is the empty tuple.
    report = tracker.Report("qq", work, {"aarch64": (), "riscv64-linux": ("qemu-riscv64",)})
    sample = tracker.matrix.Case("control", "ffi", "run", "pass", "main(): return", requires_extern=True)

    def compile_or_run(cmd, *args, **kwargs):
        if cmd[1:2] != ["build"]:
            return CompletedProcess(cmd, 0, "", "")
        target = cmd[3]
        header = (b"\xcf\xfa\xed\xfe\x0c\0\0\1" + bytes(4) + b"\2\0\0\0" if target == "aarch64"
                  else b"\x7fELF\2\1\1".ljust(18, b"\0") + b"\xf3\0")
        data = header.ljust(64, b"\0")
        Path(cmd[-2]).write_bytes(data)
        receipt = dict(target=target, backend_verified=True, release="--release" in cmd, artifact_bytes=len(data),
                       artifact_sha256=hashlib.sha256(data).hexdigest(), verified_functions=1, verified_instructions=2)
        return CompletedProcess(cmd, 0, json.dumps(receipt), "")

    with patch.object(tracker.matrix, "_run_cmd", side_effect=compile_or_run) as run:
        tracker.run_matrix(report, [sample], {}, str(work))
    commands = [call.args[0] for call in run.call_args_list]
    assert len(commands) == 8, commands
    for index, name in enumerate(report.targets):
        for mode, flags in enumerate(([], ["--release"])):
            start = 4 * index + 2 * mode
            build, execute = commands[start:start + 2]
            expected = ["qq", "build", "-t", name, "--verify-output", *flags, "--receipt", "-"]
            assert build[:build.index("-o")] == expected, build
            assert execute == [*report.targets[name], build[-2]], execute
    assert not report.gaps, report.gaps

    # A build has no test output mixed into its diagnostics. Never execute an
    # artifact when the compiler reports that verification failed.
    error = "error[verify-output]: missing return at offset 0x4"
    with patch.object(tracker.matrix, "_run_cmd", return_value=CompletedProcess([], 0, "", error)) as run:
        tracker.run_matrix(report, [sample], {}, str(work / "failed"))
    assert report.result()["clusters"] == {"verify-output/missing return": 4}, report.result()
    assert len(run.call_args_list) == 4 and all(c.args[0][1] == "build" for c in run.call_args_list)

    report = tracker.Report("qq", work, {"riscv64-linux": ()})
    responses = [
        CompletedProcess([], 0, "{}", ""),
        CompletedProcess([], 1, "", "compiler failed"),
        CompletedProcess([], 1, "", "timeout.qq: error[E122]"),
        CompletedProcess([], 1, "", "backend does not support extern calls"),
        TimeoutExpired(["qq", "build"], 25),
        CompletedProcess([], 1, "", "error[verify-output]: missing branch at offset 0x2"),
    ]
    with patch.object(tracker.matrix, "_run_cmd", side_effect=responses):
        for i in range(3):
            tracker.run_matrix(report, [sample], {}, str(work / f"phase-{i}"))
    assert report.result()["clusters"] == {
        "invalid build receipt": 1, "build": 1, "diagnostic/E122": 1, "extern": 1, "timeout": 1,
        "verify-output/missing branch": 1,
    }, report.result()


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
    assert not missing.counts and not wine.counts
    assert len(missing.blocked["aarch64/std"]) == len(missing.blocked["aarch64/safety"]) == 2
    assert [r["reason"] for r in wine.blocked[tracker.WINDOWS + "/std"]] == ["test compiler build failed"] * 2


def wine_cleanup(work):
    if os.name == "nt":
        return
    (work / "drive_c").mkdir()
    (work / "dosdevices").mkdir()
    (work / "dosdevices/z:").symlink_to("/")
    # Losing a command helper must fail the sweep without erasing hundreds of results.
    target = tracker.WINDOWS
    args = argparse.Namespace(bin=Path(sys.executable), wine=Path(sys.executable),
                              std=work, target=[target], dev=False)

    def finished(args, report):
        assert report.drive == work / "drive_c"
        report.record(target, "tests", "already ran")

    with patch.dict(os.environ, WINEPREFIX=str(work)), patch.object(tracker, "sweep", finished), \
            patch.object(tracker.subprocess, "run", return_value=CompletedProcess([], 0)), \
            patch.object(tracker.subprocess, "Popen") as launch:
        proc = launch.return_value
        proc.poll.return_value = None
        proc.wait.side_effect = [TimeoutExpired(["cmd"], 10), 0]
        result = tracker.analyze(args)
        proc.kill.assert_called_once()
        assert result["clusters"] == {"wine helper": 1}, result
        assert result["counts"][target + "/tests"] == {"passed": 1, "total": 1}, result


def smoke(qq, work):
    source = work / "entry.qq"
    for declaration in ("fn!main()", "pub fn!main()", "x() int {0} main()"):
        source.write_text(declaration + " int: 23", encoding="utf-8")
        assert tracker.has_main(qq, source, os.environ)
    source.write_text('test "actual": assert(f"{"main()"}"=="main()")', encoding="utf-8")
    assert not tracker.has_main(qq, source, os.environ)

    # Each child shares its output stream with all other children and the compiler.
    source.write_text('const N=1test "legend": puts("error[verify-output]: bad branch at offset 0x4")\n'
                      'test "works": assert(N==1)\n', encoding="utf-8")
    target = "x86_64-linux"
    report = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
    tracker.run_tests(report, target, "tests", [source], os.environ)
    assert report.counts[target + "/tests"] == {"total": 2, "passed": 2}, report.result()
    source.write_text(source.read_text(encoding="utf-8") + 'test "failed assertion": assert(false)\n'
                      'test "out of bounds":\n a byte[2]=[1,2]\n print_u(a[args_len()+2] as uint)\n'
                      'test "division":\n x=args_len()\n print_u(9/(x-x))\n', encoding="utf-8")
    tracker.run_tests(report, target, "tests", [source], os.environ)
    assert report.result()["clusters"] == {"trap/0x01": 1, "trap/0x05": 1, "trap/0x10": 1}, report.result()

    for gap in report.gaps:
        assert gap["detail"].count("qq trap") == 1, gap
    source.write_text('test "quoted":\n puts("error[verify-output]: bad branch")\n puts("' + "z" * 860 +
                      '")\n puts("timeout")\n assert(false)\n', encoding="utf-8")
    noisy = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
    tracker.run_tests(noisy, target, "tests", [source], os.environ)
    assert noisy.result()["clusters"] == {"trap/0x01": 1}, noisy.result()
    assert "qq trap 0x01" in noisy.gaps[0]["detail"], noisy.gaps

    # The matrix combines stdout and stderr in its human-readable detail.
    # The status still identifies both an unexpected trap and a wrong trap.
    loud = 'main() uses io:\n puts("error[verify-output]: sample")\n puts("timeout")\n'
    code = loud + " assert(false)\n"
    missing = loud + ' puts("qq trap 0x05")\n'
    matrix = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
    cases = [tracker.matrix.Case("unexpected", "runtime", "run", "pass", code),
             tracker.matrix.Case("wrong", "runtime", "run", "trap:0x05", code),
             tracker.matrix.Case("missing", "runtime", "run", "trap:0x05", missing),
             tracker.matrix.Case("interp_missing", "runtime", "run", "trap:0x05", missing,
                                 profiles=(("interp", ("-t", "interp")),))]
    tracker.run_matrix(matrix, cases, os.environ, str(work))
    assert matrix.result()["clusters"] == {"trap/0x01": 4, "safety runtime": 3}, matrix.result()

    # Filtering for "short" also selects "shorter". The first assertion
    # belongs only to the latter and cannot explain both failures.
    source.write_text('test "shorter": assert(false)\ntest "short":\n x=args_len()\n print_u(1/(x-x))\n',
                      encoding="utf-8")
    mixed = tracker.Report(qq, tracker.ROOT / "std", {target: ()})
    tracker.run_tests(mixed, target, "tests", [source], os.environ)
    assert mixed.result()["clusters"] == {"ambiguous test output": 1, "trap/0x01": 1}, mixed.result()

    # The Linux CI job must exercise both an inline driver and a verified executable.
    args = argparse.Namespace(bin=qq.resolve(), target=["x86_64-linux"], std=tracker.ROOT / "std", wine=None,
                              suite=["tests"], filter=["drop_live_cleanup_order.qq", "numeric_runtime_edges.qq"],
                              dev=False)
    result = tracker.analyze(args)
    assert not result["gaps"] and not result["blocked"], result
    assert result["counts"] == {
        "x86_64-linux/" + key: {"passed": 1, "total": 1}
        for key in ("tests", "test program builds", "test program runs")
    }, result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        reports(Path(tmp))
        artifacts(Path(tmp))
        profiles(Path(tmp))
        unavailable(Path(tmp))
        wine_cleanup(Path(tmp))
        if args.qq:
            smoke(args.qq.resolve(), Path(tmp))
    print("PASS direct coverage accounting and explicit runtime targets")
