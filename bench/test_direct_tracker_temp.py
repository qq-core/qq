#!/usr/bin/env python3
"""Use the physical temporary root for tracker artifacts."""
import argparse
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import direct_burndown as tracker


def check(work):
    storage = work / "storage"
    storage.mkdir()
    alias = work / "alias"
    alias.symlink_to(storage, target_is_directory=True)
    drive = work / "wine"
    drive.mkdir()
    report = tracker.Report("qq", tracker.ROOT / "std", {"x86_64-linux": ()}, drive=drive)
    wine = tracker.Report("qq", tracker.ROOT / "std", {tracker.WINDOWS: ("wine",)}, drive=drive)
    rows = []

    def record(label, folder):
        path = Path(folder)
        if not path.is_dir():
            raise AssertionError(f"missing artifact folder for {label}: {path}")
        rows.append((label, path.parent))

    def build(result, target, suite, source, folder, child):
        record(suite + " " + target, folder)
        result.record(target, suite, source)

    args = argparse.Namespace(suite=["selfhost", "safety"], filter=None, std=report.sdk)
    with patch.object(tempfile, "tempdir", str(alias)), patch.object(tracker, "build", build), \
            patch.object(tracker.matrix, "build_cases", return_value=[]), \
            patch.object(tracker, "run_matrix", side_effect=lambda _, cases, child, folder: record("safety", folder)):
        tracker.run_binary(report, "x86_64-linux", "program", "main.qq", None, {})
        tracker.run_binary(wine, tracker.WINDOWS, "program", "main.qq", None, {})
        tracker.sweep(args, report)
    expected = [("program builds x86_64-linux", storage), ("program builds x86_64-windows", drive),
                ("selfhost x86_64-linux", storage), ("safety", storage)]
    if rows != expected:
        raise AssertionError(f"wrong artifact roots: {rows!r}")

    case = tracker.matrix.Case("linked", "runtime", "run", "pass", "",
                               profiles=(("native", ("-t", "native")),))
    passed = tracker.matrix.RunResult(True, "ok")
    with patch.object(tracker.matrix, "run_case", return_value=passed) as run:
        tracker.run_matrix(report, [case], {}, str(alias))
    if [Path(call.args[3]) for call in run.call_args_list] != [storage]:
        raise AssertionError(f"wrong safety matrix root: {run.call_args_list!r}")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        check(Path(root).resolve())
    print("PASS direct tracker temporary roots")
