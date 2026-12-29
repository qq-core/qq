#!/usr/bin/env python3
"""Check ownership timelines in ordinary and cutover diagnostics."""

import argparse
import json
from pathlib import Path
import tempfile

from test_diag_timeline import BORROW, CONFLICT, CUTOVER, MOVE, NAME, OWNER, ROOT, events, run


SOURCE = """import std/vec
import std/iter
cursor() uses alloc:
 v=vec.new<uint>()
 it=v.iter_ref()
 use moved=v
 _=it.next()
"""


def check(binary, wd):
    (wd / NAME).write_text(SOURCE, encoding="utf-8")
    expected = events((OWNER, 4, 2), (BORROW, 5, 5), (MOVE, 6, 12), (CONFLICT, 7, 4))
    for flags, col in (((), 12), ((CUTOVER,), 2)):
        (row,) = json.loads(run(binary, wd, NAME, "--json", *flags).stdout)["errors"]
        if not ((row["code"], row["line"], row["col"]) == ("E130", 7, 4)):
            raise AssertionError(row)
        if not (row["mutation"] == dict(file=NAME, line=6, col=col)):
            raise AssertionError(row)
        if not (row["timeline"] == expected):
            raise AssertionError(("borrow timeline", binary, flags, row))
        if not ("suggest" not in row):
            raise AssertionError(row)
        text = run(binary, wd, NAME, *flags).stderr
        if not (b"owner created at 4:2 -> borrow starts at 5:5 -> owner moved at 6:12" in text):
            raise AssertionError(text)


def mixed_post_safety(binary, wd):
    source = """struct Owner: n uint
Owner.close(): n=0
consume(v Owner): v.close()
work():
 o=Owner{1}
 consume(o)
 _=o.n
main(): work()
"""
    for code, suffix, flags in (
        ("E105", "allocate() uses alloc: _=0\nother(): allocate()\n", ()),
        ("E135", "other() uses io: _=0\n", ("--freestanding",)),
        ("E136", "", ("--stack-limit", "1")),
    ):
        (wd / NAME).write_text(source + suffix, encoding="utf-8")
        rows = json.loads(run(binary, wd, NAME, "--json", *flags).stdout)["errors"]
        if not ([r["code"] for r in rows] == ["E123", code]):
            raise AssertionError(rows)
        if not (rows[0]["timeline"] == events((OWNER, 5, 2), (MOVE, 6, 10), (CONFLICT, 7, 4))):
            raise AssertionError(rows)
        if not ("timeline" not in rows[1]):
            raise AssertionError(rows)
        plain = run(binary, wd, NAME, *flags).stderr
        if not (b"  timeline: owner created at 5:2 -> owner moved at 6:10 -> conflict at 7:4" in plain):
            raise AssertionError(plain)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-borrow-timeline-") as folder:
        for binary in (args.qqc.resolve(), args.qq.resolve()):
            check(binary, Path(folder))
            mixed_post_safety(binary, Path(folder))
    print("PASS ordinary E123 and E130 ownership timelines and cutover E130 evidence in both compilers")
