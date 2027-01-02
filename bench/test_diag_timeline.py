#!/usr/bin/env python3
"""Check causal ownership sites, display columns and the scope of deferred cleanup suggestions."""

import argparse
import json
from pathlib import Path
import tempfile

from diag_timeline_projection_cases import DEFERRED_RECEIVER, ITERATOR_FIELD_MOVE, PROJECTED, STORED_VIEW
from test_diag_display_columns import ROOT, run


NAME = "owner.qq"
CUTOVER = "--safety-cfg-cutover"
NORMAL = """import std/str
struct Owner: x uint
Owner.close(): _=x
Owner.view() *uint: &x
consume(v Owner): v.close()
transfer(flag bool):
 a=Owner{1}
 if flag: consume(a)
 else: consume(a)
 _=a.x
rebind():
 a=Owner{1}
 consume(a)
 a=Owner{2}
 consume(a)
 _=a.x
maybe(flag bool):
 a=Owner{1}
 if flag: a=Owner{2}
 consume(a)
 _=a.x
stale():
 a=Owner{1}
 v=a.view()
 b=a
 _=*v
 b.close()
mutate() uses alloc {
 use buf=str.buf_from("hi")
 _="é"; view=buf.as_str()
 _="界"; buf.push("x")
 _="🫥"; _=view.len
 _=view.len
}
swap(a,b *uint): *a=*b
alias() { _="é"; x=4; swap(&x,&x) }
managed() uses alloc:
 use buf=str.buf_new()
 buf.close()
mut G uint
const_pair(a,b const *uint) uses state { G=8; _=*a+*b }
global_call() uses state: const_pair(&G,&G)
looped(o ?Owner):
 while v=o: consume(v)
"""
POSITIVE = """import std/str as text
import std/vec
consume(b text.Buf) uses alloc: b.close()
list(v vec.Vec<uint>) uses alloc: v.close()
explicit() uses alloc:
 greeting=text.buf_from("héllo")
 defer greeting.close()
 consume(greeting)
array() uses alloc:
 ids=vec.with_cap<uint>(3)
 defer ids.close()
 list(ids)
"""
NEGATIVE = """import std/str
consume(b str.Buf) uses alloc: b.close()
read() uses alloc:
 b=str.buf_from("saved")
 defer b.close()
 defer { _=b.len }
 consume(b)
input(v str.Buf) uses alloc:
 b=v
 defer b.close()
 consume(b)
struct Fake: x uint
Fake.close(): _=x
Fake.take() Fake: Fake{x}
sink(s Fake): s.close()
fake():
 s=Fake{3}
 defer s.close()
 sink(s)
follow() uses alloc:
 b=str.buf_new()
 defer b.close()
 consume(b)
 _=b.len
optional(b str.Buf,n uint=0) uses alloc: b.close()
defaults() uses alloc:
 b=str.buf_new()
 defer b.close()
 optional(b)
"""
DEFERRED = """import std/str
consume(b str.Buf) uses alloc: b.close()
swap(a,b *uint): *a=*b
multi() uses alloc:
 b=str.buf_new()
 defer { _=b.len; b.close() }
 consume(b)
nested(flag bool) uses alloc:
 b=str.buf_new()
 defer:
  defer b.close()
  _=b.len
 consume(b)
 if flag: return
early(b str.Buf) uses alloc:
 defer { _=b.len }
 consume(b)
stale() uses alloc:
 use b=str.buf_from("hi")
 s=b.as_str()
 defer { _=s.len }
 b.push("x")
scoped() uses alloc:
 b=str.buf_new()
 if true:
  defer b.close()
  consume(b)
 _=b.len
alias():
 x=2
 defer { _="é"; swap(&x,&x) }
"""
REBOUND = """import std/str
replaced() uses alloc:
 use left=str.buf_from("one")
 use right=str.buf_from("two")
 view=left.as_str()
 view=right.as_str()
 right.push("x")
 _=view.len
same(flag bool) uses alloc:
 use b=str.buf_from("one")
 view=b.as_str()
 if flag: view=b.as_str()
 b.push("x")
 _=view.len
changed() uses alloc:
 b=str.buf_from("one")
 b=str.buf_from("two")
 view=b.as_str()
 b.push("x")
 _=view.len
 b.close()
older() uses alloc:
 b=str.buf_from("one")
 b=str.buf_from("two")
 view=b.as_str()
 b=str.buf_from("three")
 _=view.len
 b.close()
"""
ARGUMENTS = """import std/str
struct Row: n str.Buf
take(owner str.Buf,s str) byte uses alloc { owner.close(); s[0] }
first() byte uses alloc:
 x=str.buf_from("a")
 s=x.as_str()
 take(s=s,owner=x)
last() byte uses alloc:
 x=str.buf_from("b")
 s=x.as_str()
 take(x,s)
field() uses alloc:
 r=Row{str.buf_new()}
 defer: r.n.close()
 r.n.close()
"""
ORDINARY = """import std/str
slot(s []*uint):
 for p in s:
  q=&s[0]
  *q=p
name(n uint) uint uses alloc:
 s str = match n {
  0: "no"
  _ {
   b=str.buf_from("hi")
   b
  }
 }
 s.len
"""
FIELD_ALIASES = """import std/vec
struct Row: a,b uint
struct Pair: left,right Row
swap(a,b *uint): *a=*b
same(r Row): swap(&r.a,&r.a)
other(r Row): swap(&r.a,&r.b)
nested(p Pair): swap(&p.left.b,&p.left.b)
reversed(p Pair): swap(b=&p.right.a,a=&p.right.a)
indexed(i,j uint) { xs=[1,2]; swap(&xs[i],&xs[j]) }
pair(s const []uint,n uint): _=s.len+n
sibling() uses alloc:
 use v=vec.new<uint>()
 v.push(1)
 f=|x uint| { v.push(x); v.len }
 pair(v[..], f(9))
update(row *Row,n *uint): row.a=*n
parent(p Pair): update(&p.left,&p.left.a)
both(r,s Row,early bool):
 defer { swap(&r.a,&r.a); swap(&s.b,&s.b) }
 if early: return
mixed(r Row):
 a byte[4]
 _=[a[..2],a[2..]]; swap(&r.a,&r.a)
struct Window: x,y bytes
combine(win Window,x,y *uint): *x=*y
joined(m uint):
 a byte[4]
 combine(Window{a[..2],a[2..]},&m,&m)
"""
OWNER = "owner_created"
BORROW = "borrow_origin"
END = "borrow_end"
MOVE = "move_site"
CONFLICT = "conflict_op"
CLEANUP = "deferred_cleanup"


def require(condition, *detail):
    if not condition:
        raise AssertionError(*detail)


def events(*sites):
    return [dict(kind=kind, file=NAME, line=line, col=col) for kind, line, col in sites]


def errors(binary, wd, *, transfers=False):
    result = run(binary, wd, NAME, "--json", CUTOVER)
    report = json.loads(result.stdout)
    require(report["safety_cfg_cutover"]["legacy_safety_runs"] == 0, report)
    rows = report["errors"]
    for row in rows:
        require(row["code"] in {"E123", "E130", "E132"}, row)
        timeline = row.get("timeline", [])
        require(1 <= len(timeline) <= 4, row)
        require(sum(e["kind"] == CONFLICT for e in timeline) == 1, row)
        require(("fix" in row) == transfers and row.get("validated", False) is transfers, row)
    return rows


def causal_sites(binary, wd):
    (wd / NAME).write_text(NORMAL, encoding="utf-8")
    rows = errors(binary, wd)
    actual = {(r["code"], r["line"]): r["timeline"] for r in rows}
    expected = {
        ("E123", 10): events((OWNER, 7, 2), (MOVE, 8, 19), (CONFLICT, 10, 4)),
        ("E123", 16): events((OWNER, 14, 2), (MOVE, 15, 10), (CONFLICT, 16, 4)),
        ("E123", 21): events((MOVE, 20, 10), (CONFLICT, 21, 4)),
        ("E130", 26): events((OWNER, 23, 2), (BORROW, 24, 4), (MOVE, 25, 4), (CONFLICT, 26, 5)),
        ("E130", 32): events((OWNER, 29, 2), (BORROW, 30, 15), (END, 31, 11), (CONFLICT, 32, 14)),
        ("E130", 33): events((OWNER, 29, 2), (BORROW, 30, 15), (END, 31, 11), (CONFLICT, 33, 4)),
        ("E132", 36): events((OWNER, 36, 19), (BORROW, 36, 29), (CONFLICT, 36, 32)),
        ("E123", 39): events((OWNER, 38, 2), (CONFLICT, 39, 2), (CLEANUP, 38, 2)),
        # The callee writes a global. The two const reads do not conflict with each other.
        ("E132", 42): events((CONFLICT, 42, 27)),
        # On the backedge the same operand is the move and the next conflicting read.
        ("E123", 44): events((OWNER, 43, 8), (MOVE, 44, 10), (CONFLICT, 44, 10)),
    }
    require(actual == expected and len(rows) == len(expected), (binary, actual))
    alias = next(r for r in rows if r["code"] == "E132")
    require(alias["col"] == 24, alias)
    view = next(r for r in rows if r["line"] == 32)
    require(view["binding"]["col"] == 15 and view["mutation"]["col"] == 11, view)
    plain = run(binary, wd, NAME, CUTOVER).stderr.splitlines()
    for chain in (
        b"owner created at 29:2 -> borrow starts at 30:14 -> borrow ends at 31:9 -> conflict at 32:11",
        b"owner created at 23:2 -> borrow starts at 24:4 -> owner moved at 25:4 -> conflict at 26:5",
        b"owner created at 38:2 -> conflict at 39:2 -> deferred cleanup at 38:2",
        b"owner created at 43:8 -> conflicting move at 44:10",
    ):
        require(b"  timeline: " + chain in plain, (binary, chain, plain))
    require(b"owner.qq:8:19: note: owner moved here" in plain, plain)
    require(not any(line.startswith(b"owner.qq:44:10: note:") for line in plain), plain)
    require(b"owner.qq:31:9: note: borrow invalidated here" in plain, plain)
    require(b"owner.qq:30:14: note: view declared here" in plain, plain)
    # The ordinary mode carries its own binding and mutation sites.
    legacy = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
    view = next(r for r in legacy if r["code"] == "E130" and r["line"] == 32)
    require(view["binding"] == dict(file=NAME, line=30, col=10), view)
    require(view["timeline"] == expected["E130", 32], view)
    require(b"  timeline: owner created at 29:2 -> borrow starts at 30:14 -> borrow ends at 31:9 -> conflict at 32:11"
            in run(binary, wd, NAME).stderr.splitlines(), view)
    import diag_ownership_help
    diag_ownership_help.verify(binary, wd, NAME, CUTOVER, rows, legacy)
    (wd / NAME).write_text(ORDINARY)
    existing = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
    require([r["timeline"] for r in existing] == [
        events((BORROW, 3, 2), (CONFLICT, 5, 3)),
        events((OWNER, 10, 4), (CONFLICT, 11, 4)),
    ], existing)
    (wd / NAME).write_text(REBOUND, encoding="utf-8")
    diag_ownership_help.reassigned(binary, wd)
    actual = {r["line"]: r["timeline"] for r in errors(binary, wd)}
    # A later assignment to the view or the owner must not change which value was borrowed.
    require(actual[8] == events((OWNER, 4, 2), (BORROW, 6, 7), (END, 7, 2), (CONFLICT, 8, 4)))
    require(actual[20] == events((OWNER, 17, 2), (BORROW, 18, 7), (END, 19, 2), (CONFLICT, 20, 4)))
    require(actual[27] == events((OWNER, 24, 2), (BORROW, 25, 7), (END, 26, 2), (CONFLICT, 27, 4)))


def projected(binary, wd):
    (wd / NAME).write_text(PROJECTED, encoding="utf-8")
    rows = errors(binary, wd)
    by_line = {r["line"]: r for r in rows}
    require(set(by_line) == {5, 12, 17, 19, 25} and len(rows) == 5, rows)
    # An implicit drop names the binding. Only the field close is the source operation.
    require(by_line[5]["binding"]["line"] == 5 and by_line[5]["mutation"]["line"] == 8, rows)
    require(by_line[5]["timeline"] == events((OWNER, 5, 2), (BORROW, 7, 4), (CONFLICT, 8, 2)))
    require(by_line[19]["timeline"] == events((OWNER, 19, 2), (BORROW, 21, 4), (CONFLICT, 22, 2), (CLEANUP, 19, 2)))
    # Removing the element creates a distinct owner. An explicit second close has its own conflict.
    require(by_line[12]["timeline"] == events((OWNER, 12, 2), (CONFLICT, 13, 2)))
    require(by_line[17]["timeline"] == events((OWNER, 15, 2), (CONFLICT, 17, 2)))
    require(by_line[25]["timeline"] == events((OWNER, 24, 6), (MOVE, 25, 4), (CONFLICT, 25, 4)))
    if not (by_line[25]["binding"] == {"file": NAME, "line": 24, "col": 6}):
        raise AssertionError(by_line[25])
    if not ("mutation" not in by_line[25]):
        raise AssertionError(by_line[25])
    require(all("suggest" not in r for r in rows))
    plain = run(binary, wd, NAME, CUTOVER).stderr.splitlines()
    require(b"  timeline: owner created at 5:2 -> borrow starts at 7:4 -> conflict at 8:2" in plain, plain)
    require(b"  timeline: owner created at 24:6 -> conflicting move at 25:4" in plain, plain)
    require(b"owner.qq:16:2: note: related ownership operation here" in plain, plain)
    require(b"owner.qq:5:2: note: owner created here" in plain, plain)
    require(not any(line.startswith(b"owner.qq:25:4: note:") for line in plain), plain)
    require(not any(b"note: view declared here" in line for line in plain), plain)
    (wd / NAME).write_text(DEFERRED_RECEIVER)
    rows = errors(binary, wd)
    require(len(rows) == 1 and rows[0]["timeline"] == events((OWNER, 4, 2), (CONFLICT, 6, 2), (CLEANUP, 5, 2)), rows)
    plain = run(binary, wd, NAME, CUTOVER).stderr.splitlines()
    require(b"owner.qq:5:2: note: cleanup scheduled here" in plain, plain)
    require(not any(line.startswith(b"owner.qq:6:2: note:") for line in plain), plain)
    # An owning iteration element binds at the loop and the field move is rejected.
    (wd / NAME).write_text(ITERATOR_FIELD_MOVE)
    rows = errors(binary, wd)
    require({(r["code"], r["line"], r["col"]) for r in rows} == {("E123", 7, 12), ("E123", 10, 2)}, rows)
    moved, implicit = sorted(rows, key=lambda r: r["line"])
    require(moved["binding"] == {"file": NAME, "line": 6, "col": 2} and "mutation" not in moved, moved)
    require(moved["timeline"] == events((OWNER, 6, 2), (MOVE, 7, 12), (CONFLICT, 7, 12)), moved)
    require("binding" not in implicit and "mutation" not in implicit, implicit)
    require(implicit["timeline"] == events((MOVE, 10, 2), (CONFLICT, 10, 2)), implicit)


def moved_arguments(binary, wd):
    # Named arguments reverse the owners. Each use needs the history of its own value.
    (wd / NAME).write_text("""struct H: n uint
H.close(): _=n
pair(a,b H) { a.close(); b.close() }
f(h,g H) { k=h; m=g; pair(b=g,a=h) }
""", encoding="utf-8")
    expected = [events((OWNER, 4, 5), (MOVE, 4, 19), (CONFLICT, 4, 29)),
                events((OWNER, 4, 3), (MOVE, 4, 14), (CONFLICT, 4, 33))]
    for flags in ((), (CUTOVER,)):
        rows = json.loads(run(binary, wd, NAME, "--json", *flags).stdout)["errors"]
        require([r["timeline"] for r in rows] == expected, rows)
        require(all(r["code"] == "E123" and r.get("help") for r in rows), rows)


def arguments(binary, wd):
    (wd / NAME).write_text(ARGUMENTS)
    rows = errors(binary, wd)
    # Grouping nonfinal arguments must preserve the same loan target as a final argument.
    views = {r["line"]: r["timeline"] for r in rows if r["code"] == "E130"}
    require(views == {
        7: events((OWNER, 5, 2), (BORROW, 6, 4), (MOVE, 7, 17), (CONFLICT, 7, 2)),
        11: events((OWNER, 9, 2), (BORROW, 10, 4), (MOVE, 11, 7), (CONFLICT, 11, 9)),
    }, rows)
    # Projected receivers prove a scheduled close but do not justify taking the owner.
    fields = [r for r in rows if r["line"] == 14]
    require(fields and all(r["timeline"] == events((OWNER, 13, 2), (CONFLICT, 14, 9), (CLEANUP, 14, 2)) for r in fields), rows)
    require(all("suggest" not in r for r in fields))


def field_aliases(binary, wd):
    (wd / NAME).write_text(FIELD_ALIASES)
    rows = errors(binary, wd)
    # A pair of field paths is exact even with named operands. A runtime index may differ.
    actual = {(r["line"], r["col"]): r["timeline"] for r in rows if r["code"] == "E132"}
    require(actual == {
        (5, 14): events((OWNER, 5, 6), (BORROW, 5, 19), (CONFLICT, 5, 24)),
        (7, 17): events((OWNER, 7, 8), (BORROW, 7, 22), (CONFLICT, 7, 32)),
        (8, 19): events((OWNER, 8, 10), (BORROW, 8, 26), (CONFLICT, 8, 39)),
        (9, 31): events((CONFLICT, 9, 31)),
        (15, 2): events((OWNER, 12, 2), (BORROW, 15, 7), (CONFLICT, 15, 14)),
        (17, 17): events((OWNER, 17, 8), (BORROW, 17, 24), (CONFLICT, 17, 32)),
        # Each call occurs on both exits but has just one source location.
        (19, 10): events((OWNER, 18, 6), (BORROW, 19, 15), (CONFLICT, 19, 20), (CLEANUP, 19, 2)),
        (19, 27): events((OWNER, 18, 8), (BORROW, 19, 32), (CONFLICT, 19, 37), (CLEANUP, 19, 2)),
        (23, 4): events((CONFLICT, 23, 4)),
        (23, 21): events((OWNER, 21, 7), (BORROW, 23, 26), (CONFLICT, 23, 31)),
        (28, 10): events((CONFLICT, 28, 10)),
        (28, 2): events((CONFLICT, 28, 2)),
    } and len(rows) == len(actual), rows)
    plain = run(binary, wd, NAME, CUTOVER).stderr
    require(b"owner.qq:15:7: note: conflicting operand here" in plain, plain)
    require(b"owner.qq:15:14: note: conflicting call here" in plain, plain)
    require(b"conflicting operand at 15:7 -> conflict at 15:14" in plain, plain)


def e132_related_notes(binary, wd):
    for text, primary, binding, mutation, notes, timeline_label, timeline in (
        ("""take(a: [1]OwnedFn(uint) uint) uint uses alloc: 1
bad() uses alloc:
 f OwnedFn(uint) uint=move |x| { x }
 a=[f]
 _=a[0](take(a))
""", (5, 14), (5, 4), (5, 14), ["5:4: note: closure address needed here"], b"closure address needed at 5:4",
         events((OWNER, 4, 2), (BORROW, 5, 4), (MOVE, 5, 14), (CONFLICT, 5, 14))),
        ("""import std/vec
bad() uses alloc:
 use v=vec.new<uint>()
 v.push(1)
 f=|| { v.push(2); 0 }
 _=v[..][f()]
""", (6, 4), (6, 4), (6, 10), ["6:10: note: conflicting call here"],
         b"conflict at 6:4", events((OWNER, 3, 2), (CONFLICT, 6, 4))),
    ):
        (wd / NAME).write_text(text, encoding="utf-8")
        rows = errors(binary, wd)
        require(len(rows) == 1 and rows[0]["code"] == "E132", rows)
        (row,) = rows
        require((row["line"], row["col"]) == primary and row["timeline"] == timeline, row)
        for key, (line, col) in (("binding", binding), ("mutation", mutation)):
            require(row[key] == dict(file=NAME, line=line, col=col), row)
        plain = run(binary, wd, NAME, CUTOVER).stderr
        require([line for line in plain.splitlines() if b": note: " in line]
                == [f"{NAME}:{note}".encode() for note in notes] and timeline_label in plain, plain)


def deferred_bodies(binary, wd):
    (wd / NAME).write_text(DEFERRED, encoding="utf-8")
    rows = errors(binary, wd)
    # The nested action runs on both the early return and fallthrough. The
    # read after the if is outside the deferred body, even on the same path.
    expected = {
        (6, 12): events((OWNER, 5, 2), (MOVE, 7, 10), (CONFLICT, 6, 12), (CLEANUP, 6, 2)),
        (6, 19): events((OWNER, 5, 2), (MOVE, 7, 10), (CONFLICT, 6, 19), (CLEANUP, 6, 2)),
        (11, 9): events((OWNER, 9, 2), (MOVE, 13, 10), (CONFLICT, 11, 9), (CLEANUP, 11, 3)),
        (12, 5): events((OWNER, 9, 2), (MOVE, 13, 10), (CONFLICT, 12, 5), (CLEANUP, 10, 2)),
        (16, 12): events((OWNER, 15, 7), (MOVE, 17, 10), (CONFLICT, 16, 12), (CLEANUP, 16, 2)),
        (21, 12): events((BORROW, 20, 4), (END, 22, 2), (CONFLICT, 21, 12), (CLEANUP, 21, 2)),
        (26, 9): events((OWNER, 24, 2), (MOVE, 27, 11), (CONFLICT, 26, 9), (CLEANUP, 26, 3)),
        (28, 4): events((OWNER, 24, 2), (CONFLICT, 28, 4)),
        (31, 18): events((OWNER, 30, 2), (BORROW, 31, 23), (CONFLICT, 31, 26), (CLEANUP, 31, 2)),
    }
    require({(r["line"], r["col"]) for r in rows} == expected.keys(), rows)
    for r in rows:
        require(r["timeline"] == expected[r["line"], r["col"]] and "suggest" not in r, r)
    plain = run(binary, wd, NAME, CUTOVER).stderr
    require(b"conflict at 12:5 -> deferred cleanup at 10:2" in plain, plain)
    require(b"conflict at 31:25 -> deferred cleanup at 31:2" in plain, plain)


def repairs(binary, wd):
    path = wd / NAME
    src = POSITIVE.replace("\n", "\r\n").encode()
    path.write_bytes(src)
    compact = run(binary, wd, NAME, "--compact").stdout.splitlines()
    require(compact[1].endswith(b"(try `greeting.take()`)") and compact[2].endswith(b"(move at 8:10)"), compact)
    legacy = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
    move = next(r for r in legacy if r["code"] == "E123" and r["line"] == 8)
    require(move["timeline"][-3:] == events((MOVE, 8, 10), (CONFLICT, 8, 10), (CLEANUP, 7, 2)))
    rows = errors(binary, wd, transfers=True)
    require([(r["line"], r["msg"]) for r in rows] == [
        (7, "close of moved owning value 'greeting'"),
        (11, "close of moved owning value 'ids'"),
    ], rows)
    for r in rows:
        line = r["line"]
        col, name = (10, "greeting") if line == 7 else (7, "ids")
        at = src.index(f"({name})".encode()) + 1
        fix = dict(line=line+1, p=[at, at+len(name)], old=name, new=name+".take()")
        require(r["fix"] == fix and "suggest" not in r, r)
        require(r["timeline"] == events((OWNER, line-1, 2), (MOVE, line+1, col), (CONFLICT, line, 8), (CLEANUP, line, 2)), r)
    path.write_text(NEGATIVE)
    rows = errors(binary, wd)
    require({6, 10, 18, 24, 28} <= {r["line"] for r in rows}, rows)
    require(all("suggest" not in r for r in rows), rows)
    for r in rows:
        if r["line"] in (5, 6, 10, 18, 22, 28):
            require(r["timeline"][-1] == events((CLEANUP, r["line"], 2))[0], r)
        if r["line"] == 24:
            require(r["timeline"][-1]["kind"] == CONFLICT, r)
    require(b".take()" not in run(binary, wd, NAME, CUTOVER).stderr)


def held_argument(binary, wd):
    (wd / NAME).write_text(STORED_VIEW)
    rows = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
    require([(r["code"], r["line"], r["col"]) for r in rows] == [
        ("E130", 9, 22), ("E130", 10, 5), ("E130", 19, 4), ("E130", 27, 4),
        ("E130", 35, 22), ("E130", 36, 5),
    ], rows)
    for pair, owner, site in ((rows[:2], 5, 9), (rows[4:], 29, 35)):
        for row in pair:
            require(row["binding"] == dict(file=NAME, line=owner+1, col=2), row)
            require(row["timeline"] == events((OWNER, owner, 2), (BORROW, site, 8), (END, site-1, 3),
                                              (CONFLICT, row["line"], row["col"])), row)
    # The two checkers can select different owners at a shared mutation site.
    require(rows[2]["timeline"] == events((BORROW, 16, 2), (END, 18, 2), (CONFLICT, 19, 4)), rows[2])
    # The borrow in the first arm never reaches the clear in the second.
    require(rows[3]["timeline"] == events((BORROW, 22, 2), (END, 26, 3), (CONFLICT, 27, 4)), rows[3])


def deep_field_arguments(binary, wd):
    # The field suffix lies beyond the packed path. Check both prefix orders.
    levels = "".join(f"struct P{i+1}: inner P{i}\n" for i in range(20))
    path = "p" + ".inner" * 20
    source = "struct P0: a,b uint, slots uint[2]\n" + levels + f"""write(a,b *uint): *a=*b
parent(r *P0,b *uint): r.a=*b
f(p *P20,i,j uint):
 write(&{path}.a,&{path}.a)
 parent(&{path},&{path}.a)
 parent(b=&{path}.a,r=&{path})
 write(&{path}.a,&{path}.b)
 write(&{path}.slots[i],&{path}.slots[j])
"""
    (wd / NAME).write_text(source)
    rows = errors(binary, wd)
    require([(r["code"], r["line"], r["col"]) for r in rows] == [("E132", n, 2) for n in (25, 26, 27, 29)], rows)
    lines = source.splitlines()
    for row in rows[:3]:
        n = row["line"]
        call = lines[n - 1]
        require(row["timeline"] == events((OWNER, 24, 3), (BORROW, n, call.index("&") + 1),
                                           (CONFLICT, n, call.rindex("&") + 1)), row)
    require(rows[-1]["timeline"] == events((CONFLICT, 29, 2)), rows[-1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-timeline-", dir=Path.cwd()) as folder:
        for binary in (args.qqc.resolve(), args.qq.resolve()):
            moved_arguments(binary, Path(folder))
            causal_sites(binary, Path(folder))
            projected(binary, Path(folder))
            arguments(binary, Path(folder))
            field_aliases(binary, Path(folder))
            e132_related_notes(binary, Path(folder))
            deferred_bodies(binary, Path(folder))
            repairs(binary, Path(folder))
            held_argument(binary, Path(folder))
            deep_field_arguments(binary, Path(folder))
    print("PASS ownership timelines and checked cleanup suggestions in both compilers")


if __name__ == "__main__":
    main()
