#!/usr/bin/env python3
"""Check by-value iteration and owner lifetimes across repeated loop entries."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from cases import build_cases
from diag_ownership_help import COPY, ITERATION
from safety_cfg_cutover import check_report
from safety_cfg_parity import ROOT, compare, run

ITEM = """struct Item: n uint
Item.close(): _=n
"""
JOINED_POINTERS = """import std/str
f(c bool) uses alloc:
 a=str.buf_new()
 b=str.buf_new()
 p=&a
 for _ in (if c: *p else: b): a.push("x")

struct Pair: left,right str.Buf
fields(c bool) uses alloc:
 a=Pair{str.buf_new(),str.buf_new()}
 b=str.buf_new()
 p=&a
 for _ in (if c: p.left else: b): p.right.push("x")
 for _ in (if c: (*p).left else: b): a.left.push("x")

rebind(c bool) uses alloc:
 a=str.buf_new()
 b=str.buf_new()
 p=&a
 for _ in (if c: *p else: b): p=&b

arm(c bool) uses alloc:
 a=str.buf_new()
 b=str.buf_new()
 p=&a
 for _ in (if c { p=&b; *p } else: b): a.push("x")
"""
MESSAGE = ("cannot move owning element out of iterator in 'for' "
           "(use '.iter_ref()' to borrow, '.into_iter()' to consume, or index with '&')")
VIEW_MESSAGE = "use of view invalidated by owner mutation"
ITERATION_MESSAGE = "iteration uses a view invalidated by owner mutation"
# Read, binding, mutation and expected cursor origin. Ordinary reads
# have no cursor and retain their binding as the borrow origin.
ITERATION_SITES = {
    **{"iteration_choice_" + name: [((13, 2), (13, 2), (13, col), (13, 12))] for name, col in (
        ("fields", 42), ("match", 56), ("projected", 38), ("fallback", 38), ("optional", 36), ("mixed", 47),
    )},
    "deferred_iteration": [((4, 10), (4, 10), (4, 22), (4, 19))],
    "joined_pointers": [
        ((6, 2), (6, 2), (6, 31), (6, 12)),
        ((14, 2), (14, 2), (14, 38), (14, 12)),
    ],
    "slice_iter_table": [((1, 17), (1, 26), (1, 29), (1, 26))],
    "w127_iter_continue": [((6, 2), (6, 2), (6, 22), (6, 11))],
    "iteration_reserve_backing": [
        ((7, 2), (6, 9), (8, 3), (6, 9)),
        ((9, 5), (6, 9), (8, 3), None),
    ],
}
REBORROW_SITES = {
    "read_in_loop_before_mutation": ((7, 11), (5, 4), (8, 3)),
    "deferred_read_before_mutation": ((6, 18), (5, 4), (7, 2)),
}


def by_value():
    for name, ty, body, sites in (
        ("repeat", "Item[2]", "for x in a: _=x.n", [(4, 2)]),
        ("first", "[]Item", "for x in a: return", [(4, 2)]),
        ("ignored", "const []Item", "for _ in a: break", [(4, 2)]),
        ("filtered", "Item[2]", "for i,x in a if i>0: break", [(4, 2)]),
        ("trusted", "Item[2]", "trust { for x in a: break }", [(4, 10)]),
        ("successive", "Item[2]", "for x in a: break\n for x in a: return", [(4, 2), (5, 2)]),
        ("unreachable", "Item[2]", "return\n for x in a: break", []),
        ("copy", "uint[2]", "for x in a: _=x", []),
    ):
        yield name, ITEM + f"f(a {ty}):\n {body}\n", sites
    vector = "import std/vec\n" + ITEM + "f(v *vec.Vec<Item>) uses alloc:\n"
    yield "pointer", vector + " for x in v: break\n", [(5, 2)]
    yield "borrowed", vector + " for x in v.iter_ref(): _=x.n\n", []


def tuple_reentry():
    # A consuming iterator unpacks a fresh hidden pair on every successful next().
    yield "tuple_iterator", ITEM + """struct Pairs: left uint
Pairs.next() ?(Item,Item):
 if left==0: return none
 left--
 (Item{1},Item{2})
f():
 for a,b in Pairs{2}: _=a.n+b.n
""", []
    yield "tuple_alternating", ITEM + """f():
 for i..2:
  p=(Item{1},Item{2})
  if i==0:
   a,_=p
   _=a.n
  else:
   _,b=p
   _=b.n
""", []
    source = ITEM + "f():\n p=(Item{1},Item{2})\n"
    for index, targets, name in (
        (0, "_,b", "tuple_discard_closed"), (1, "b,_", "tuple_discard_right"),
        (0, "b,_", "tuple_keep_left"), (1, "_,b", "tuple_keep_right"),
    ):
        code = source + f" p.{index}.close()\n {targets}=p\n _=b.n\n"
        yield name, code, [("E123", 6, 2, "use of closed/freed value")]
    yield "tuple_move_closed", source + " p.0.close()\n b=p\n _=b.1.n\n", [
        ("E123", 6, 4, "cannot move 'p' with a closed field")
    ]
    yield "tuple_arena_reuse", """import std/mem
f() uses alloc:
 p=(mem.arena_new(64),1)
 s=p.0.dup("abc") ?? ""
 a,b=p
 p=(mem.arena_new(64),b)
 a.close()
 _=s.len
""", [("E130", 8, 4, VIEW_MESSAGE)]
    yield "tuple_retained_view", """import std/str
f() uses alloc:
 p=(str.buf_from("a"),str.buf_from("b"))
 s=p.0.as_str()
 a,b=p
 _=a.len+b.len
 p=(str.buf_from("a"),str.buf_from("b"))
 _=s.len
""", [("E130", 8, 4, VIEW_MESSAGE)]


# The hidden iterator and its generated next call share the loop location.
# An explicit next call has its own span and a separately declared owner.
STRUCTURAL = {
    "structural_for": (" for item in p.errors.into_iter(): e.push(item)", (), (5, 2), (5, 36)),
    "structural_while": (" it=p.errors.into_iter()\n while item=it.next(): e.push(item)",
                         (("owner_created", 5, 2),), (6, 13), (6, 24)),
}


def cases():
    for name, (code, *_) in STRUCTURAL.items():
        yield name, """import std/vec
struct Issue: code str
struct Policy: errors vec.Vec<Issue>
report(p *Policy,e *vec.Vec<Issue>) uses alloc:
""" + code + "\n", None
    yield from tuple_reentry()
    for name, source, sites in by_value():
        yield name, source, [("E123", line, col, MESSAGE) for line, col in sites]
    fixtures = {c.name: c.code for c in build_cases()}
    fixtures["deferred_iteration"] = """import std/str
f() uses alloc:
 a=str.buf_from("xyz")
 defer { for _ in a: a.push("x") }
"""
    fixtures["joined_pointers"] = JOINED_POINTERS
    for name in ("iteration_indexed_owner", "iteration_choice_siblings"):
        yield name, fixtures[name], []
    for name, sites in ITERATION_SITES.items():
        source = fixtures[name]
        if name == "iteration_choice_fields":
            source += ' for _ in (if false: a.left else: a.right): a.left.push("x")\n'
        yield name, source, [("E130", *primary, VIEW_MESSAGE) for primary, _, _, _ in sites]
    alias = ITEM + """f():
 owner=Item{1}
 p=&owner
 for i..2:
  q Item
  _=p.n
  p=&q
"""
    yield "prior_open", alias, []
    yield "prior_close", alias + "  q.close()\n", [("E130", 8, 5, VIEW_MESSAGE)]
    view = """import std/vec
main() uses alloc:
 values=vec.with_cap<uint>(1)
 values.push(7)
 saved=values.ref(0)
 {invalidate}
 assert(*saved==7)
"""
    for reason, operation, message in (
        ("mutation", "values.push(11)", VIEW_MESSAGE),
        ("close", "values.close()", "use of view after owner was closed"),
        ("move", "moved=values", "use of view after owner was moved"),
    ):
        yield f"stale_after_{reason}", view.format(invalidate=operation), [("E130", 7, 10, message)]
    borrowed = """import std/vec
main() uses alloc panic:
 v=vec.new<uint>()
 v.push(11)
 p=v.ref(0)
"""
    for name, body in (
        ("read_in_loop_before_mutation", " for i..3:\n  assert(*p==11)\n  v.push(i)\n"),
        ("deferred_read_before_mutation", " defer { assert(*p==11) }\n v.push(2)\n"),
    ):
        primary, _, _ = REBORROW_SITES[name]
        yield name, borrowed + body, [("E130", *primary, VIEW_MESSAGE)]


def position(row):
    return row["line"], row["col"]


NAMED_READS = {
    ("iteration_reserve_backing", 9, 5): ("s", "b"),
    ("stale_after_mutation", 7, 10): ("saved", "values"),
    ("read_in_loop_before_mutation", 7, 11): ("p", "v"),
    ("deferred_read_before_mutation", 6, 18): ("p", "v"),
}


def check(binary, path, expected):
    if expected:
        def message(line, col, text):
            if names := NAMED_READS.get((path.stem, line, col)):
                view, owner = names
                return f"use of '{view}' invalidated by mutation of '{owner}'"
            return text
        expected = [(code, line, col, message(line, col, msg)) for code, line, col, msg in expected]
    report, _ = run(binary, path.relative_to(ROOT), not expected)
    assert report["fns_solved"] and not report["fns_widened"]
    shadow = [(d["code"], d["primary"]["line"], d["primary"]["col"], d["msg"])
              for d in report["findings"]]
    if expected is not None and sorted(shadow) != expected:
        raise AssertionError((shadow, expected))
    sites = ITERATION_SITES.get(path.stem, [])
    locations = [entry[:3] for entry in sites]
    if sites:
        actual = [tuple(position(d[k]) for k in ("primary", "origin", "invalidation")) for d in report["findings"]]
        assert actual == locations, (actual, locations)
    proc = subprocess.run([binary, "check", "--json", "--safety-cfg-cutover", path],
                          cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
                          capture_output=True, text=True, timeout=60)
    rows = check_report(json.loads(proc.stdout), proc.returncode, require_solver_work=True)
    # The full mode includes imported modules. Check every finding in the fixture.
    local_rows = [r for r in rows if Path(r["file"]).name == path.name]
    if sites:
        actual = [(position(r), position(r["binding"]), position(r["mutation"])) for r in local_rows]
        assert actual == locations, (actual, locations)
        for row, (_, binding, _, cursor) in zip(local_rows, sites, strict=True):
            origins = [position(e) for e in row["timeline"] if e["kind"] == "borrow_origin"]
            if origins != [cursor or binding]:
                raise AssertionError((origins, cursor or binding, row))
            # Both reads of an element borrowed from a separate buffer keep the view advice.
            advice = COPY if path.stem == "iteration_reserve_backing" else ITERATION
            if row.get("help") != advice:
                raise AssertionError((row, advice))
        iterations = {primary for primary, _, _, cursor in sites if cursor}
        expected = [(code, line, col, ITERATION_MESSAGE if (line, col) in iterations else message)
                    for code, line, col, message in expected]
    if path.stem == "deferred_iteration":
        # The cleanup retains its place when all four events are needed.
        timeline = [(e["kind"], *position(e)) for e in local_rows[0]["timeline"]]
        if timeline != [("borrow_origin", 4, 19), ("borrow_end", 4, 22),
                        ("conflict_op", 4, 10), ("deferred_cleanup", 4, 2)]:
            raise AssertionError(timeline)
    if path.stem.startswith("stale_after_"):
        row, = local_rows
        assert (position(row["binding"]), position(row["mutation"])) == ((5, 8), (6, 2)), row
    repair_at = {
        "stale_after_mutation": (7, 10),
        "iteration_reserve_backing": (9, 5),
        "tuple_arena_reuse": (8, 4),
        "tuple_retained_view": (8, 4),
    }.get(path.stem)
    if path.stem in STRUCTURAL:
        _, owner, advance, conflict = STRUCTURAL[path.stem]
        stale = [r for r in local_rows if r["code"] == "E130"]
        wanted = [*owner, ("borrow_origin", *advance), ("borrow_end", *advance), ("conflict_op", *conflict)]
        if len(stale) != 1 or [(e["kind"], *position(e)) for e in stale[0]["timeline"]] != wanted:
            raise AssertionError((path.stem, local_rows, wanted))
        return report
    if repair_at:
        repair = ". Use the view before the mutation or borrow again afterward if the owner is still live."
        expected = [(code, line, col, msg + repair if (line, col) == repair_at else msg)
                    for code, line, col, msg in expected]
    if reborrow := REBORROW_SITES.get(path.stem):
        row, = local_rows
        actual = (position(row), position(row["binding"]), position(row["mutation"]))
        if actual != reborrow:
            raise AssertionError((actual, reborrow))
        repair = ". Borrow a fresh view at the point of use if the owner still holds the value you need."
        expected = [(code, line, col, msg + repair) for code, line, col, msg in expected]
    local = [(r["code"], *position(r), r["msg"]) for r in local_rows]
    if sorted(local) != expected:
        raise AssertionError((local, expected))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, required=True)
    parser.add_argument("--selfhost", type=Path, required=True)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if os.path.samefile(*binaries):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    failures = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_iter_", dir=ROOT / "target") as folder:
        for name, source, expected in cases():
            total += 1
            path = Path(folder) / (name + ".qq")
            path.write_text(source)
            try:
                stage0 = check(binaries[0], path, expected)
                selfhost = check(binaries[1], path, expected)
                compare(stage0, selfhost)
            except AssertionError as error:
                print("FAIL", name, error)
                failures += 1
    print(f"Iterator moves passed {total - failures}/{total} paired cases")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
