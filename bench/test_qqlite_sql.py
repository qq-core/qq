#!/usr/bin/env python3
"""Compare native and verified SQL boundaries and bindings against the host SQLite."""

import argparse
from contextlib import closing
from itertools import product
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile

from direct_host import direct_runner, matches_target, source_facts
from direct_linux import TARGETS
from verify_receipts import build_probe, replay_receipt

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "bench/qqlite/engine/sql_split.qq"
BAD_SCRIPTS = (b"SELECT 1;SELECT ?0", b"SELECT 'abc", b"SELECT 1\0;")


def statements():
    for pattern, count in (("?,?1,?", 2), ("?5,?2,?,?6,?1", 6),
                           ("@ä,?2,$v::t(key),@ä", 3), ("?1,:x,:x,?2", 2)):
        for scalar, comment in product(("1e-2", "'a;''b'", "x'3b'", "coalesce('?', ';')"),
                                       ("", " /* ?9 ; */", " -- :x;\n")):
            yield f'SELECT {pattern},{scalar}{comment} AS "π;?"', count
    yield "SELECT ?00003,?3,?1,?", 4
    yield "CREATE TABLE t(x)", 0
    trigger = "CREATE TEMP TRIGGER tr AFTER INSERT ON t BEGIN SELECT 'END;'; -- ;\n SELECT 42; END"
    yield "EXPLAIN " + trigger, 0
    yield "EXPLAIN QUERY PLAN " + trigger, 0
    yield trigger, 0
    yield "INSERT INTO t VALUES(:n)", 1
    yield "SELECT * FROM t", 0


def sqlite_slots(db, sql):
    # SQLite counts the largest numbered slot, including holes. Omitting all
    # bindings keeps the check independent of Python's named binding rules.
    try:
        db.execute(sql).fetchall()
    except sqlite3.ProgrammingError as error:
        match = re.fullmatch(r"Incorrect number of bindings supplied\. "
                             r"The current statement uses ([0-9]+), and there are 0 supplied\.", str(error))
        if match is None:
            raise
        return int(match[1])
    return 0


def sqlite_oracle():
    source = []
    expected = []
    with closing(sqlite3.connect(":memory:")) as db:
        for sql, count in statements():
            if not sqlite3.complete_statement(sql + ";"):
                raise ValueError(f"incomplete statement {sql!r}")
            slots = sqlite_slots(db, sql)
            if slots != count:
                raise ValueError(f"SQLite has {slots} slots for {sql!r}, expected {count}")
            source.append(sql + ";")
            expected.append(f"{slots}\t{sql}\0")
    script = ("; -- ;\n".join(source) + " /* trailing */").encode()
    return script, "".join(expected).encode(), len(source)


def check(command, label, oracle):
    script, expected, count = oracle
    got = subprocess.run(command, input=script, capture_output=True, timeout=15)
    if (got.returncode, got.stdout, got.stderr) != (0, expected, b""):
        raise ValueError(f"{label} differs from SQLite on SQL boundaries or parameter slots, {got!r}")
    for bad in BAD_SCRIPTS:
        got = subprocess.run(command, input=bad, capture_output=True, timeout=15)
        if (got.returncode, got.stdout, got.stderr) != (3, b"", b""):
            raise ValueError(f"{label} did not reject {bad!r} before writing output, {got!r}")
    print(f"PASS {label} SQLite {sqlite3.sqlite_version}, {count} statements, {len(BAD_SCRIPTS)} rejected scripts")


def check_verified(qq, work, settings, oracle, wasmtime):
    targets = [(target, direct_runner(target, ROOT)) for target in TARGETS]
    if wasmtime is not None:
        targets.append(("wasm32-wasi", (wasmtime.resolve(), "run")))
    for target, runner in targets:
        if runner is None:
            raise ValueError(f"{target} requires a native host or an emulator")
    probe = build_probe(qq, ROOT, work, settings)
    for release in (False, True):
        profile = "release" if release else "dev"
        reference = None
        for target, runner in targets:
            image = work / f"{target}-{profile}"
            proof = replay_receipt(qq, probe, target, SOURCE, image, settings, release=release)
            if not matches_target(image.read_bytes(), target):
                raise ValueError(f"{target} {profile} has the wrong artifact format or CPU")
            reference = source_facts(proof, reference, SOURCE, target)
            check((*runner, image), f"{target} {profile} verified", oracle)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", default=str(ROOT / "bin/qq"))
    parser.add_argument("--target", default="native")
    parser.add_argument("--verify-output", action="store_true",
                        help="also verify and run the SQL oracle on each direct Linux target in both profiles")
    parser.add_argument("--wasmtime", type=Path, help="add WASI development and release runs to --verify-output")
    args = parser.parse_args()
    if args.wasmtime is not None and not args.verify_output:
        parser.error("--wasmtime requires --verify-output")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    oracle = sqlite_oracle()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        exe = work / "split"
        subprocess.run([args.qq, "build", "--release", "-t", args.target, "-o", exe, SOURCE],
                       env=settings, check=True, timeout=60)
        check((exe,), f"{args.target} release", oracle)
        if args.verify_output:
            check_verified(args.qq, work, settings, oracle, args.wasmtime)


if __name__ == "__main__":
    main()
