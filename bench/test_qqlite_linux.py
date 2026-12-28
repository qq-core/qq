#!/usr/bin/env python3
"""Exercise Linux SQLite file locks and crash recovery in temporary directories."""

import argparse
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile

from qqlite.durability import test_journal, test_locks
from qqlite.durability.verified import linux_host, verified_drivers

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "bench/qqlite/durability"


def exercise(build, work, label, fault=None):
    test_locks.run(build("lock_probe"), work)
    print(f"PASS {label} SQLite {sqlite3.sqlite_version}, OFD locks and 4096 contended increments")
    test_journal.run(build("journal_probe"), work, fault)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", default=str(ROOT / "bin/qq"))
    parser.add_argument("--target", default="native")
    parser.add_argument("--expect-sqlite", help="require a specific linked SQLite version")
    parser.add_argument("--exe-dir", type=Path, help="use existing instrumented drivers")
    parser.add_argument("--faults", action="store_true", help="inject I/O failures into C11 binaries")
    parser.add_argument("--cc", default="cc")
    parser.add_argument("--verify-output", action="store_true",
                        help="also verify and run the direct Linux drivers in both build profiles")
    args = parser.parse_args()
    if not linux_host(parser, required=args.verify_output):
        return
    if args.expect_sqlite and sqlite3.sqlite_version != args.expect_sqlite:
        parser.error(f"expected SQLite {args.expect_sqlite}, found {sqlite3.sqlite_version}")
    if args.faults and args.target != "native":
        parser.error("fault injection needs the C11 runtime")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()

        def build(name):
            if args.exe_dir:
                return args.exe_dir.resolve() / name
            exe = work / name
            subprocess.run([args.qq, "build", "--release", "-t", args.target, "-o", exe, SRC / (name + ".qq")],
                           env=settings, check=True, timeout=120)
            return exe

        fault = None
        if args.faults:
            fault = work / "fault.so"
            subprocess.run([args.cc, "-std=c11", "-fPIC", "-shared", "-O2", SRC / "fault.c", "-o", fault],
                           check=True, timeout=60)
        exercise(build, work, args.target, fault)
        if args.verify_output:
            drivers = (SRC / "lock_probe.qq", SRC / "journal_probe.qq")
            for folder, label, images in verified_drivers(args.qq, work, settings, drivers):
                exercise(images.__getitem__, folder, label)
                print(f"PASS {label} lock and rollback probes")


if __name__ == "__main__":
    main()
