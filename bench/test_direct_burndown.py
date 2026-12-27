#!/usr/bin/env python3
"""Keep incomplete runs, unchecked artifacts and host substitutions out of the pass count."""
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
    path = os.path.relpath(source, tracker.ROOT)
    one = dict(file=path, name="one", ok=True)
    two = dict(file=path, name="two", ok=False)
    report = tracker.Report("qq", work, {"riscv64-linux": ()})

    def submit(rc, data, stderr=b""):
        response = CompletedProcess([], rc, json.dumps(data).encode(), stderr)
        with patch.object(tracker.subprocess, "run", return_value=response):
            tracker.run_tests(report, "riscv64-linux", "tests", [source], {})

    submit(0, dict(total=2, passed=2, failed=0, cases=[one]))
    submit(0, dict(total=1, passed=1, failed=0, cases=[one]))
    submit(0, dict(total=2, passed=1, failed=0, skipped=1, cases=[one, dict(two, skipped=True)]))
    submit(1, dict(total=2, passed=2, failed=0, cases=[one, dict(two, ok=True)]))
    for offset in (4, 28):
        submit(1, dict(total=2, passed=1, failed=1, cases=[one, two]),
               f"error[verify-output]: invalid store at offset 0x{offset:x}".encode())
    blocked = dict(total=2, passed=0, failed=2, cases=[dict(one, ok=False), two])
    error = b"backend does not support extern calls"
    responses = [
        CompletedProcess([], 1, json.dumps(blocked).encode(), error),
        CompletedProcess([], 0, json.dumps(dict(total=1, passed=1, failed=0, cases=[one])).encode(), b""),
        CompletedProcess([], 1, json.dumps(dict(total=1, passed=0, failed=1, cases=[two])).encode(), error),
    ]
    with patch.object(tracker.subprocess, "run", side_effect=responses):
        tracker.run_tests(report, "riscv64-linux", "tests", [source], {})
    result = report.result()
    assert result["clusters"] == {
        "extern": 1, "shared driver/extern": 1,
        "invalid test report": 2, "incomplete test report": 1, "skipped": 1, "verify-output/invalid store": 2,
    }, result
    assert result["counts"]["riscv64-linux/tests"]["passed"] == 4, result


def artifacts(work):
    target = "x86_64-linux"
    report = tracker.Report("qq", work, {target: ()})
    payload = b"driver"
    receipt = dict(target=target, backend_verified=True, release=True, artifact_bytes=len(payload),
                   artifact_sha256=hashlib.sha256(payload).hexdigest())
    for field in (dict(target="aarch64"), dict(backend_verified=False), dict(artifact_sha256="0" * 64)):
        def compile_driver(cmd, **kwargs):
            Path(cmd[cmd.index("-o") + 1]).write_bytes(payload)
            return CompletedProcess(cmd, 0, json.dumps(receipt | field).encode(), b"")

        with patch.object(tracker.subprocess, "run", side_effect=compile_driver):
            assert tracker.build(report, target, "app builds", "main.qq", work, {}) is None
    assert report.result()["clusters"] == {"build": 3}, report.result()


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


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        reports(Path(tmp))
        artifacts(Path(tmp))
        profiles(Path(tmp))
    print("PASS direct coverage accounting and explicit runtime targets")
