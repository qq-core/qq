#!/usr/bin/env python3
"""Use the physical temporary root for tracker artifacts."""
import argparse
import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import direct_burndown as tracker


def compiler_cache(work, alias, storage, driver=None):
    source = work / "pair.qq"
    source.write_text('test "first": assert(true)\ntest "second": assert(false)\n', encoding="utf-8")
    target = tracker.WINDOWS if driver else "x86_64-linux"
    report = tracker.Report("qq", work, {target: ()})
    child = {"QQ_CACHE_DIR": str(work)}
    paths = []

    def run(cmd, *, env, **kwargs):
        raw = env["QQ_CACHE_DIR"]
        if driver and not raw.startswith("Z:/"):
            raise AssertionError(f"Wine needs a guest cache path, got {raw}")
        cache = Path(raw[2:] if driver else raw)
        if cache.parent != storage or any(cache.iterdir()):
            raise AssertionError(f"expected a private empty cache under {storage}, got {cache}")
        paths.append(cache)
        (cache / "record").touch()
        if cmd[-2:] == ["-k", "second"]:
            raise TimeoutExpired(cmd, 120)
        cases = [dict(file=cmd[-1], name=name, ok=name == "first") for name in ("first", "second")]
        data = dict(total=2, passed=1, failed=1, cases=cases, target=target, release=True,
                    verified_drivers=1, backend_verified=True)
        return CompletedProcess(cmd, 1, json.dumps(data).encode(), b"qq trap 0x01")

    with patch.object(tempfile, "tempdir", str(alias)), patch.object(tracker.subprocess, "run", run):
        tracker.run_tests(report, target, "compiler-tests", [source], child, wine_driver=driver)
    if len(set(paths)) != 2 or any(p.exists() for p in paths) or child != {"QQ_CACHE_DIR": str(work)}:
        raise AssertionError((paths, child))
    if report.result()["clusters"] != {"isolation timeout": 1}:
        raise AssertionError(report.result())


def check(work):
    storage = work / "storage"
    storage.mkdir()
    alias = work / "alias"
    alias.symlink_to(storage, target_is_directory=True)
    compiler_cache(work, alias, storage)
    compiler_cache(work, alias, storage, "qq.exe")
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
        tracker.sweep(args, report, {})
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
