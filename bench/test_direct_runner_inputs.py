#!/usr/bin/env python3
"""Reject reports whose standalone runner or safety inputs changed during a sweep."""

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


def main():
    with TemporaryDirectory() as tmp:
        for name in ("bench/test_reactor.py", "bench/stdlib_cases/fs_path_time.py",
                     "tools/direct_programs.py"):
            reject_edit(Path(tmp), name)
    print("PASS standalone oracle, nested safety and tracker module edits invalidate a direct sweep")


if __name__ == "__main__":
    main()
