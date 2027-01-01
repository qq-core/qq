#!/usr/bin/env python3
"""Keep independent solver reports at the source sites that triggered them."""

import argparse
import json
from pathlib import Path
import tempfile

from test_scfg_cutover_gate import ROOT, cases as gate_cases, check


def cases():
    yield "indirect_cleanup", "E123", """import std/vec
count() uint uses alloc:
 v=vec.new<uint>()
 if true:
  use p=&v
  v=vec.new<uint>()
 v.len
""", [(7, 2)]
    yield "view_cleanup", "E130", """import std/str
size() uint uses alloc:
 b=str.buf_from("sample")
 v=b.as_str()
 if true:
  use p=&b
 v.len
""", [(7, 2)]
    yield "reverse_cleanup", "E123", """struct Item: n uint
Item.close(): n=0
f() uint:
 v=Item{4}
 if true:
  use p=&v
  use q=&v
 v.n
""", [(6, 3), (8, 2)]
    yield "separate_exits", "E123", """import std/vec
f(c bool) uses alloc:
 v=vec.new<uint>()
 use p=&v
 if c:
  v.close()
  return
 v.close()
""", [(4, 2), (7, 3)]
    yield "pointer_reads", "E130", """struct Raw: n uint
Raw.close(): n=0
Raw.ptr() *uint: &n
main() uint:
 r=Raw{n=3}
 p=r.ptr()
 r.close()
 (*p)+(*p)
""", [(8, 4), (8, 9)]
    yield "guard_payload", "E130", """struct Raw: n uint
Raw.close(): n=0
Raw.ptr() ?*uint: &n
Raw.view() *uint: &n
main() uint:
 r=Raw{n=3}
 v=r.ptr()
 other=r.view()
 r.close()
 if payload=v: return *payload+*other
 0
""", [(10, 13), (10, 33)]
    # The headers share a line. Both writes in the first loop affect one cursor.
    yield "sibling_cursors", "E130", """f(c bool,a,b []uint):
 if c { for x in a { a[0]=x; a[1]=x } } else { for y in b { b[0]=y } }
""", [(2, 9), (2, 48)]
    yield "nested_cursors", "E130", """f(a,b []uint):
 for x in a: for y in b { a[0]=x; b[0]=y }
""", [(2, 2), (2, 14)]
    # Re-entering the inner loop reads saved again. Keep that error at saved.
    for name, inner, outer, sites in (
        ("repeat_both", "", "", [(5, 24)]),
        ("repeat_outer", "; break", "", [(5, 24)]),
        ("repeat_inner", "", "; break", [(5, 15)]),
        ("repeat_neither", "; break", "; break", []),
    ):
        yield name, "E130", f"""import std/str
f(a []uint) uses alloc:
 b=str.buf_from("abc")
 saved=b.as_str()
 for _ in a {{ for _ in saved {{ b.push("!"){inner} }}{outer} }}
""", sites
    # A rejected input and an independent step can share a line.
    for name, expr, sites in (
        ("saved_then_cursor", "saved", [(6, 11), (6, 26)]),
        ("conditional_iterable", '(if c: saved else: "abc")', [(6, 18), (6, 46)]),
        ("split_iterable", "(\n  saved\n )", [(7, 3), (8, 13)]),
    ):
        yield name, "E130", f"""import std/str
f(c bool,a []uint) uses alloc:
 b=str.buf_from("abc")
 saved=b.as_str()
 b.push("0")
 for _ in {expr} {{ _=c }}; for x in a {{ a[0]=x }}
""", sites
    # The condition and the loop read different views of the same buffer.
    yield "condition_and_cursor", "E130", """import std/str
f(a []uint) uses alloc:
 b=str.buf_from("abc")
 saved=b.as_str()
 for _ in a: for _ in (if saved.len!=0: b.as_str() else: b.as_str()) { b.push("!") }
""", [(5, 14), (5, 27)]
    # Either array element can supply the first loan. The stale input and the
    # later cursor read have different owners and require separate fixes.
    for name, values in (("left_stale", "a.as_str(),b.as_str()"), ("right_stale", "b.as_str(),a.as_str()")):
        yield name, "E130", f"""import std/str
f() uses alloc:
 a=str.buf_from("a")
 b=str.buf_from("b")
 items=[{values}]
 a.push("0")
 for _ in items: b.push("!")
""", [(7, 2), (7, 11)]
    # A reset on a break path affects the next entry through the input.
    yield "reenter_array", "E130", """import std/str
f(outer []uint,c bool) uses alloc:
 a=str.buf_from("a")
 b=str.buf_from("b")
 items=[a.as_str(),b.as_str()]
 a.push("0")
 for _ in outer {
  for _ in (
   items
  ) { if c { b.push("!"); break } }
 }
""", [(9, 4)]
    # The first loop can be empty. The second write then changes a live view.
    yield "distinct_writes", "E130", """import std/str
f(a []uint) uses alloc:
 b=str.buf_from("b")
 saved=b.as_str()
 for _ in a: b.push("1")
 for _ in saved: b.push("2")
""", [(6, 2), (6, 11)]
    # A stale argument and the fresh result can share a write and owner.
    yield "argument_and_cursor", "E130", """import std/str
fresh(s,old str) str: s
f(outer []uint) uses alloc:
 b=str.buf_from("b")
 saved=b.as_str()
 for _ in outer:
  for _ in fresh(b.as_str(),
   saved
  ): b.push("!")
""", [(7, 3), (8, 4)]
    yield "named_operands", "E130", """import std/str
pair(a,b str) uint: a.len+b.len
f() uses alloc:
 b=str.buf_from("x")
 saved=b.as_str()
 b.push("!")
 _=pair(
  b=saved, a=saved
 )
""", [(8, 5), (8, 14)]
    # The result of a match can be checked before the arms that supplied it.
    yield "match_operand", "E130", """import std/str
read(s str) uint: s.len
f(c bool) uses alloc:
 b=str.buf_from("x")
 saved=b.as_str()
 b.push("m")
 _=read(
  (match c {true: (
   saved
  ), _: (
   saved
  )})
 )
 _=saved.len
""", [(9, 4), (11, 4), (14, 4)]
    # The first argument still conflicts with the write. The last reads the changed view.
    mixed = """import std/str
take(x str,n uint,y str) uint: x.len+n+y.len
grow(b *str.Buf) uint uses alloc:
 b.push("!")
 0
f() uses alloc:
 b=str.buf_from("x")
 saved=b.as_str()
 _=take(
  saved,
  grow(&b),
  saved
 )
"""
    yield "argument_write", "E130", mixed, [(12, 3)]
    yield "argument_borrow", "E132", mixed, [(9, 4)]
    # The known alias returns its argument. A slice or a variable callback may not.
    yield "identity_operand", "E130", """import std/str
get(s str) str: s
give(s str) str: return s
tail(s str) str: s[1..]
f(c bool) uses alloc:
 b=str.buf_from("xy")
 saved=b.as_str()
 b.push("!")
 alias=get
 _=get(
  give(
   alias(saved)
  )
 )
 _=get(
  tail(saved)
 )
 pick=if c: get else: tail
 _=get(
  pick(saved)
 )
 _=saved.len
""", [(12, 10), (15, 4), (16, 8), (19, 4), (20, 8), (22, 4)]
    yield "thread_calls", "E134", """import std/os
import std/par

worker(_ os.ThreadBound) {}

main() uses alloc sync { use sc = par.scope(); sc.go(worker, os.ThreadBound{}) !_: {}; sc.go(worker, os.ThreadBound{}) !_: {} }
""", [(6, 48), (6, 88)]
    yield "thread_call_operand", "E134", """import std/cell
import std/par
struct Box: inner par.Shared<cell.Cell<uint>>

read(s par.Shared<cell.Cell<uint>>) uses alloc sync mem:
 b=par.shared(Box{inner=s})
 _=b.strong_count()
""", [(5, 1), (6, 15)]
    for name, expected, source in gate_cases():
        if name in ("closure_pointer_close", "interface_pointer_close", "returned_pointer_assign", "sibling_closures"):
            yield name, "E130", source, [(line, col) for code, line, col in expected if code == "E130"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if binaries[0].samefile(binaries[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_diagnostic_sites_", dir=ROOT / "target") as folder:
        for name, wanted_code, source, expected in cases():
            total += 1
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            results = [check(binary, path) for binary in binaries]
            sites = [sorted((line, col) for code, line, col in local.elements() if code == wanted_code)
                     for local, _, _ in results]
            if name == "indirect_cleanup":
                for _, _, rows in results:
                    (row,) = map(json.loads, rows.elements())
                    owner = dict(file=path.name, kind="owner_created", line=6, col=3)
                    if row.get("mutation") != dict(file=path.name, line=5, col=3) or owner not in row["timeline"]:
                        raise AssertionError(row)
            if name == "view_cleanup":
                for _, _, rows in results:
                    (row,) = map(json.loads, rows.elements())
                    end = dict(file=path.name, line=6, col=3)
                    if row.get("mutation") != end or dict(end, kind="borrow_end") not in row["timeline"]:
                        raise AssertionError(row)
            if name in {"separate_exits", "reverse_cleanup"}:
                earlier = [(8, 2), (6, 3)] if name == "separate_exits" else [(7, 3), (7, 3)]
                for _, _, rows in results:
                    pairs = sorted(((r["line"], r["col"]), (r["mutation"]["line"], r["mutation"]["col"]))
                                   for r in map(json.loads, rows.elements()))
                    if pairs != list(zip(expected, earlier, strict=True)):
                        raise AssertionError(pairs)
            if results[0] != results[1] or any(actual != expected for actual in sites):
                print(f"FAIL {name} {sites}, expected {expected}")
            else:
                passed += 1
    print(f"Diagnostic sites passed {passed}/{total} paired cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
