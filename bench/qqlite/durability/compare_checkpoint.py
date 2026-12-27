#!/usr/bin/env python3
"""Run the same READWRITE checkpoint client against SQLite 3.55.0 and a candidate library."""

import argparse
from contextlib import closing
from hashlib import file_digest
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
import test_qqlite_checkpoint as checks
from qqlite.perf.common import SQLITE_ID


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def build(args, folder, name, lib):
    exe = folder / name
    flags = ["-DORACLE"] if name == "sqlite" else []
    include = args.include or args.oracle.parent
    subprocess.run([args.cc, "-std=c11", "-Wall", "-Wextra", "-Werror", *flags, "-I", include,
                    HERE / "checkpoint_client.c", lib, "-lm", "-pthread", "-ldl", "-o", exe], check=True, timeout=90)
    return exe


def exercise(exe, folder):
    # Each comparison uses fresh databases with the same held readers and writers.
    # Report all divergent cases so a busy result cannot conceal a separate shrink error.
    errors = []
    steps = 0
    cases = [(checks.shrink, ()), (checks.spill, ())]
    cases.extend((checks.scenario, (n,)) for n in (512, 4096, 65536))
    for run, sizes in cases:
        try:
            steps += checks.compare(exe, folder, run, *sizes)
        except (ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
            errors.append(str(exc))
    if errors:
        raise SystemExit(f"{exe.name} checkpoint differences\n" + "\n".join(errors))
    print(f"PASS {exe.name}, {steps} checkpoints matched SQLite progress and database bytes", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle", type=Path, required=True, help="SQLite 3.55.0 object or static library")
    parser.add_argument("--include", type=Path, help="directory containing sqlite3.h, defaults to the oracle directory")
    parser.add_argument("--cc", default="cc")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--provider", type=Path, help="candidate object or static library implementing sqlite3_*")
    mode.add_argument("--check-oracle", action="store_true", help="check the C client against Python SQLite alone")
    args = parser.parse_args()
    if sys.platform != "linux" or sys.maxsize < 2**63 - 1:
        parser.error("requires 64-bit Linux")
    try:
        oracle_digest = digest(args.oracle)
        provider_digest = digest(args.provider) if args.provider else None
    except OSError as exc:
        parser.error(str(exc))
    if provider_digest == oracle_digest:
        parser.error("use a distinct provider or --check-oracle")
    with closing(sqlite3.connect(":memory:")) as db:
        source = db.execute("SELECT sqlite_source_id()").fetchone()[0]
        if source != SQLITE_ID or sqlite3.sqlite_version != "3.55.0":
            parser.error(f"Python needs SQLite 3.55.0 from the official amalgamation, found {source}")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        ref = build(args, folder, "sqlite", args.oracle)
        version = subprocess.check_output([ref], text=True, timeout=10).strip()
        if version != f"3.55.0 {SQLITE_ID}":
            parser.error(f"expected a SQLite 3.55.0 reference, found {version}")
        print(f"SQLite reference SHA-256 {oracle_digest}", flush=True)
        exercise(ref, folder)
        if args.provider:
            print(f"Provider SHA-256 {provider_digest}", flush=True)
            exercise(build(args, folder, "provider", args.provider), folder)


if __name__ == "__main__":
    main()
