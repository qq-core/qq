"""Shared checks and measurements for local database runs."""

import argparse
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import platform
import sqlite3
from statistics import median

SQLITE_ID = "2026-12-07 14:18:39 c63252be05c68d554991a6c822b67595ea358916c16f2c27d1c611000e56a985"


def positive(s):
    n = int(s)
    if n < 1:
        raise argparse.ArgumentTypeError("expected a positive count")
    return n


def arguments(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--rounds", default=12, type=positive, help="measured batches per program")
    parser.add_argument("--program", action="append", required=True, metavar="NAME=PATH",
                        help="repeat for each executable in the comparison")
    return parser


def setup(args):
    with closing(sqlite3.connect(":memory:")) as db:
        source = db.execute("SELECT sqlite_source_id()").fetchone()[0]
    if source != SQLITE_ID or sqlite3.sqlite_version != "3.55.0":
        raise SystemExit(f"Python needs SQLite 3.55.0 from the official amalgamation, found {source}")
    programs = {}
    for spec in args.program:
        label, sep, path = spec.partition("=")
        if not sep or not label or label in programs or not Path(path).is_file():
            raise SystemExit(f"expected a distinct NAME=PATH for each executable, got {spec!r}")
        programs[label] = Path(path).resolve()
    identity = {k: sha256(path.read_bytes()).hexdigest() for k, path in programs.items()}
    cpu = platform.processor() or platform.machine()
    if Path("/proc/cpuinfo").is_file():
        lines = Path("/proc/cpuinfo").read_text().splitlines()
        cpu = next((s.partition(":")[2].strip() for s in lines if s.startswith("model name")), cpu)
    cpus = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None
    metadata = dict(sqlite_source_id=source, cpu=cpu, affinity=cpus, platform=platform.platform(),
                    executable_sha256=identity, rounds=args.rounds, warmup_batches=1,
                    batch_wall_ns="Whole process including startup, I/O and checks")
    return programs, metadata


def measure(programs, rounds, run):
    # A balanced Latin square rotates each program through every position. For odd sizes reverse the next block.
    names = list(programs)
    for name in names:
        run(name, programs[name])
    samples = {name: [] for name in names}
    n = len(names)
    offsets = [i // 2 if i % 2 == 0 else -(i + 1) // 2 for i in range(n)]
    for i in range(rounds):
        order = reversed(offsets) if n % 2 and (i // n) % 2 else offsets
        for offset in order:
            name = names[(i + offset) % n]
            samples[name].append(run(name, programs[name]))
    result = {}
    for name, batches in samples.items():
        elapsed = [b["elapsed_ns"] for b in batches]
        result[name] = dict(median_ns=median(elapsed), samples=batches)
    return result
