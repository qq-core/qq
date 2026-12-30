#!/usr/bin/env python3
"""Check ownership timelines in ordinary and cutover diagnostics."""

import argparse
import json
from pathlib import Path
import tempfile

from cases import build_cases
from test_diag_timeline import BORROW, CLEANUP, CONFLICT, CUTOVER, END, MOVE, NAME, OWNER, ROOT, events, require, run


SOURCE = """import std/vec
import std/iter
cursor() uses alloc:
 v=vec.new<uint>()
 it=v.iter_ref()
 use moved=v
 _=it.next()
"""


def borrowed_cleanup(binary, wd):
    # Only the second field is closed. A set of live owners has no field order.
    for fields, statement, line, col, owner in (
        ("&l,&r", "x=R{%s}\n x.close()", 9, 2, "r"),
        ("&r,&l", "_=R{%s}", 8, 4, "l"),
        ("&l,&l", "x=R{%s}\n _=x.a.n", 8, 2, "l"),
    ):
        (wd / NAME).write_text(f"""struct H: n uint
H.close(): _=n
struct R: a,b *H
R.close(): b.close()
probe():
 l=H{{1}}
 r=H{{2}}
 {statement % fields}
main(): probe()
""", encoding="utf-8")
        for flags in ((), (CUTOVER,)):
            rows = json.loads(run(binary, wd, NAME, "--json", *flags).stdout)["errors"]
            row, = [r for r in rows if r["code"] == "E123"]
            who = f"borrowed owner '{owner}'" if flags or fields == "&l,&l" else "a borrowed owner"
            require(row["code"] == "E123" and row["msg"].startswith(f"cleanup may also close {who} ("), binary, row)
            require(row["timeline"] == events((OWNER, 6 if owner == "l" else 7, 2), (CONFLICT, line, col)), binary, row)
            require(row["msg"].encode() in run(binary, wd, NAME, *flags).stderr, binary, row)


def continue_site(binary, wd):
    # Two continue paths and fallthrough all invalidate the same view.
    (wd / NAME).write_text("""import std/vec
f() uint uses alloc:
 use v=vec.new<uint>()
 s=v.as_slice()
 for i..3:
  if i==0:
   v.push(i)
   continue
  if i==1:
   v.push(i)
   continue
  v.push(2)
 s.len
""", encoding="utf-8")
    row, = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
    require(row["code"] == "E130" and row["mutation"] == dict(file=NAME, line=7, col=4), row)
    require(row["timeline"] == events((BORROW, 4, 2), (END, 7, 4), (CONFLICT, 13, 2)), row)


def check(binary, wd):
    continue_site(binary, wd)
    borrowed_cleanup(binary, wd)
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


def deferred_invalidation(binary, wd, sources):
    expected = events((BORROW, 9, 2), (END, 11, 4), (CONFLICT, 10, 12), (CLEANUP, 10, 2))
    chain = (
        b"  timeline: borrow starts at 9:2 -> borrow ends at 11:4"
        b" -> conflict at 10:12 -> deferred cleanup at 10:2"
    )
    for name, code in sources:
        (wd / NAME).write_text(code, encoding="utf-8")
        for flags in ((), (CUTOVER,)):
            (row,) = json.loads(run(binary, wd, NAME, "--json", *flags).stdout)["errors"]
            if not ((row["code"], row["line"], row["col"]) == ("E130", 10, 12)):
                raise AssertionError(row)
            if not (row["binding"] == dict(file=NAME, line=9, col=2)):
                raise AssertionError(row)
            if not (row["mutation"] == dict(file=NAME, line=11, col=4)):
                raise AssertionError(row)
            if not (row["timeline"] == expected):
                raise AssertionError((name, binary, flags, row))
            if not ("suggest" not in row):
                raise AssertionError(row)
            text = run(binary, wd, NAME, *flags).stderr
            require(text.splitlines().count(chain) == 1, (name, binary, flags, text))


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


def callback_declaration(binary, wd):
    source = """import std/par
import std/str
work() uses alloc sync panic:
 lk=par.shared_lock(str.buf_from("hello"))
 saved="lit"
 cb Fn(*str.Buf) uses alloc = |b| { saved=b.as_str() }
 lk.mutate(cb)
 _=saved.len
"""
    (wd / NAME).write_text(source, encoding="utf-8")
    reason = "Callback declared here. Read the value or make an owned copy inside it."
    row, = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
    require((row["code"], row["line"], row["col"]) == ("E130", 7, 2), row)
    require(row["origin"] == dict(file=NAME, line=6, col=2, reason=reason, chain=[]), row)
    text = run(binary, wd, NAME).stderr
    require(text.splitlines().count(f"{NAME}:6:2: note: {reason}".encode()) == 1, text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    names = {"owned_fn_pending_global_drop", "owned_fn_index_exit_drop"}
    sources = [(case.name, case.code) for case in build_cases() if case.name in names]
    if not ({name for name, _ in sources} == names):
        raise AssertionError(sources)
    with tempfile.TemporaryDirectory(prefix="qq-borrow-timeline-") as folder:
        for binary in (args.qqc.resolve(), args.qq.resolve()):
            check(binary, Path(folder))
            deferred_invalidation(binary, Path(folder), sources)
            mixed_post_safety(binary, Path(folder))
            callback_declaration(binary, Path(folder))
    print("PASS ordinary E123 and E130 ownership timelines and cutover E130 evidence in both compilers")
