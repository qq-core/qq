#!/usr/bin/env python3
"""Exercise Linux SQLite file locks and crash recovery in temporary directories."""

import argparse
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
import tempfile

from direct_host import direct_runner, matches_target, source_facts
from direct_linux import TARGETS
from qqlite.durability import test_journal, test_locks
from verify_receipts import build_probe, replay_receipt

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "bench/qqlite/durability"


def exercise(build, work, label, fault=None):
    test_locks.run(build("lock_probe"), work)
    print(f"PASS {label} SQLite {sqlite3.sqlite_version}, OFD locks and 4096 contended increments")
    test_journal.run(build("journal_probe"), work, fault)


def executable(runner, image):
    if not runner:
        return image
    # Lock tests signal and wait for the runner's PID. Replace the launcher
    # process so there is no extra child holding a database open.
    launcher = image.with_suffix(".sh")
    launcher.write_text(f'#!/bin/sh\nexec {shlex.join((*runner, str(image)))} "$@"\n', encoding="utf-8")
    launcher.chmod(0o700)
    return launcher


def exercise_verified(qq, folder, settings):
    targets = [(target, direct_runner(target, ROOT)) for target in TARGETS]
    for target, runner in targets:
        if runner is None:
            raise ValueError(f"{target} requires a native host or an emulator")
    probe = build_probe(qq, ROOT, folder, settings)
    for release in (False, True):
        profile = "release" if release else "dev"
        references = {}
        for target, runner in targets:
            work = folder / f"{target}-{profile}"
            work.mkdir()

            def build(name):
                source, image = SRC / f"{name}.qq", work / name
                proof = replay_receipt(qq, probe, target, source, image, settings, release=release)
                if not matches_target(image.read_bytes(), target):
                    raise ValueError(f"{target} {profile} {name} has the wrong artifact format or CPU")
                references[name] = source_facts(proof, references.get(name), source, target)
                return executable(runner, image)

            exercise(build, work, f"{target} {profile} verified")
            print(f"PASS {target} {profile} verified lock and rollback probes")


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
    if sys.platform != "linux" or sys.maxsize < 2**63 - 1:
        print("SKIP requires 64-bit Linux OFD locks")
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
            exercise_verified(args.qq, work, settings)


if __name__ == "__main__":
    main()
