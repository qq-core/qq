#!/usr/bin/env python3
"""Check direct test discovery and reject inputs that change during a sweep."""

from argparse import Namespace
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import direct_burndown as tracker


def reject_edit(root, name):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    args = Namespace(bin=Path(sys.executable), wine=None, std=root / "std", dev=False,
                     target=["x86_64-linux"], suite=["tests"], filter=[])

    def change(_args, _report):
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
    if [case["name"] for case in cases] != ['selfhost/case.qq / title "# and "quotes"\nraw\\n']:
        raise AssertionError(report.result())


def main():
    with TemporaryDirectory() as tmp:
        compiler_inputs(Path(tmp))
        for name in ("bench/test_reactor.py", "bench/stdlib_cases/fs_path_time.py",
                     "tools/direct_programs.py"):
            reject_edit(Path(tmp), name)
    print("PASS direct compiler test selection and runner input checks")


if __name__ == "__main__":
    main()
