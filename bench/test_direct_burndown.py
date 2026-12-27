#!/usr/bin/env python3
"""Keep incomplete runs, unchecked artifacts and host substitutions out of the pass count."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from subprocess import CompletedProcess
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
        submit(1, dict(total=2, passed=1, failed=1, cases=[one, two]),
               f"error[verify-output]: invalid store at offset 0x{offset:x}".encode())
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
        "invalid test report": 12, "verify-output/missing return": 2,
        "incomplete test report": 1, "skipped": 1, "verify-output/invalid store": 2,
    }, result
    assert result["counts"]["riscv64-linux/tests"] == {"passed": 4, "total": 24}, result
    assert [g["name"] for g in result["gaps"] if g["cluster"] == "incomplete test report"] == [path + " / two"]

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
    # The receipt and file digest agree, but the actual driver is still x86-64.
    rejected("riscv64-linux", target="riscv64-linux")
    assert report.result()["clusters"] == {"build": 4}, report.result()


def profiles(work):
    # A Darwin profile with externs normally disappears on Linux. Explicit target
    # selection must keep it, even when the runner prefix is the empty tuple.
    report = tracker.Report("qq", work, {"aarch64": (), "riscv64-linux": ("qemu-riscv64",)})
    sample = tracker.matrix.Case("control", "ffi", "run", "pass", "main(): return", requires_extern=True)
    with patch.object(tracker.matrix, "_run_cmd", return_value=CompletedProcess([], 0, "", "")) as run:
        tracker.run_matrix(report, [sample], {}, str(work))
    commands = [call.args[0] for call in run.call_args_list]
    assert len(commands) == 8, commands
    for index, name in enumerate(report.targets):
        for mode, flags in enumerate(([], ["--release"])):
            start = 4 * index + 2 * mode
            build, execute = commands[start:start + 2]
            assert build[:build.index("-o")] == ["qq", "build", "-t", name, "--verify-output", *flags], build
            assert execute == [*report.targets[name], build[-2]], execute
    assert not report.gaps, report.gaps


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


def smoke(qq, work):
    source = work / "entry.qq"
    for declaration in ("fn!main()", "pub fn!main()", "x() int {0} main()"):
        source.write_text(declaration + " int: 23", encoding="utf-8")
        assert tracker.has_main(qq, source, os.environ)
    source.write_text('test "actual": assert(f"{"main()"}"=="main()")', encoding="utf-8")
    assert not tracker.has_main(qq, source, os.environ)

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
        if args.qq:
            smoke(args.qq.resolve(), Path(tmp))
    print("PASS direct coverage accounting and explicit runtime targets")
