#!/usr/bin/env python3
"""Check SQL boundaries and bindings against the host SQLite without linking QQ to it."""

import argparse
from contextlib import closing
from itertools import product
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "bench/qqlite/engine"


def statements():
    for pattern, params in [("?,?1,?", (None, None)), ("?5,?2,?,?6,?1", (None,) * 6),
                            ("@ä,?2,$v::t(key),@ä", {"ä": None, "2": None, "v::t(key)": None}),
                            ("?1,:x,:x,?2", {"1": None, "x": None})]:
        for scalar, comment in product(("1e-2", "'a;''b'", "x'3b'", "coalesce('?', ';')"),
                                       ("", " /* ?9 ; */", " -- :x;\n")):
            yield f'SELECT {pattern},{scalar}{comment} AS "π;?"', params
    yield "CREATE TABLE t(x)", ()
    trigger = "CREATE TEMP TRIGGER tr AFTER INSERT ON t BEGIN SELECT 'END;'; -- ;\n SELECT 42; END"
    yield "EXPLAIN " + trigger, ()
    yield "EXPLAIN QUERY PLAN " + trigger, ()
    yield trigger, ()
    yield "INSERT INTO t VALUES(:n)", {"n": None}
    yield "SELECT * FROM t", ()


def check(exe):
    source = []
    expected = []
    with closing(sqlite3.connect(":memory:")) as db:
        for sql, params in statements():
            if not sqlite3.complete_statement(sql + ";"):
                raise ValueError(f"incomplete statement {sql!r}")
            db.execute(sql, params).fetchall()
            source.append(sql + ";")
            expected.append(f"{len(params)}\t{sql}\0")
    script = ("; -- ;\n".join(source) + " /* trailing */").encode()
    got = subprocess.run([exe], input=script, stdout=subprocess.PIPE, timeout=15, check=True)
    if got.stdout != "".join(expected).encode():
        raise ValueError("the lexer changed a SQL boundary or parameter slot")
    for bad in (b"SELECT 1;SELECT ?0", b"SELECT 'abc", b"SELECT 1\0;"):
        got = subprocess.run([exe], input=bad, stdout=subprocess.PIPE, timeout=15)
        if got.returncode != 3 or got.stdout:
            raise ValueError(f"expected rejection of {bad!r} before any output")
    print(f"PASS SQLite {sqlite3.sqlite_version}, {len(source)} statements, 3 rejected scripts")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", default=str(ROOT / "bin/qq"))
    parser.add_argument("--target", default="native")
    args = parser.parse_args()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp).resolve() / "split"
        subprocess.run([args.qq, "build", "--release", "-t", args.target, "-o", exe, PACKAGE / "sql_split.qq"],
                       env=settings, check=True)
        check(exe)


if __name__ == "__main__":
    main()
