#!/usr/bin/env python3
"""Check loop invariant timing in both SCFG modes and both compilers."""
import argparse
from collections import Counter
import os
from pathlib import Path
import tempfile

from cases.limits import _BOUND_WHILE
from safety_cfg_parity import ROOT, compare
from test_scfg_coalesce_assign import shadow
from test_scfg_cutover_gate import check


def constant_guards():
    definitions = """const OFF bool=false
const HIGH uint=0x8000000000000000
const TEXT str="abc"
struct Item: n uint
Item.close(): _=n
"""
    for name, parameter, control, live in (
        ("constant_while", "c bool", "while OFF", False),
        ("typed_filter", "c bool", "for i..1 if 1<0", False),
        ("bool_compare", "c bool", "if true==OFF", False),
        ("unsigned_false", "c bool", "if !(HIGH>=HIGH)", False),
        ("unsigned_true", "c bool", "if 0<HIGH", True),
        ("shadowed_constant", "OFF bool", "if OFF", True),
        ("known_size", "n uint", "if n.size==0", False),
        ("constant_string_length", "c bool", "if TEXT.len==0", False),
    ):
        yield name, definitions + f"f({parameter}):\n v=Item{{7}}\n {control}:\n  v.close()\n  _=v.n\n", (
            [("E123", 10, 5)] if live else []
        )
    effect = """import std/str
const OFF bool=false
change(v *str.Buf) bool uses alloc {{ v.push("changed"); true }}
f() byte uses alloc:
 use v=str.buf_from("starting")
 view=v.as_str()
 if {condition}: return 0
 view[0]
"""
    yield "effect_before_false", effect.format(condition="change(&v)&&OFF"), [("E130", 8, 2)]
    yield "effect_after_false", effect.format(condition="OFF&&change(&v)"), []
    frame = """const OFF bool=false
f(p *uint{parameter}) *uint:
 n=1
 if OFF: return &n
 p
"""
    yield "unreachable_frame", frame.format(parameter=""), []
    yield "reachable_frame", frame.format(parameter=",OFF bool"), [("E122", 4, 10)]


def cases():
    # Leaving trust on one edge must not affect the fallthrough arm or a containing trust.
    borrowed = "f(c bool) uint:\n n=1\n p=&n\n"
    for name, loop, expected in (
        ("trust_break", "while true: trust { break }", [("E130", 6, 3)]),
        ("trust_guard", "while true: trust { c else break }", [("E130", 6, 3)]),
        ("trust_expr", "while true: _=trust { if c: break; 1 }", [("E130", 6, 3)]),
        ("trust_nested", "while true: trust { trust { break } }", [("E130", 6, 3)]),
        ("trust_inner", "trust { while true: break }", [("E130", 6, 3)]),
        ("trust_unreachable", "while true: trust { continue }", []),
    ):
        yield name, borrowed + " " + loop + "\n n+=1\n *p\n", expected
    yield "trust_enclosed", borrowed + " trust { while true { break }; n+=1; _=*p }\n 0\n", []
    yield "trust_defer", borrowed + " n+=1\n while true:\n  defer { _=*p }\n  trust { break }\n 0\n", [
        ("E130", 6, 14)]
    yield "trust_defer_inside", borrowed + " n+=1\n while true: trust { defer { _=*p }; break }\n 0\n", []

    yield "trust_reenter", borrowed + " while true: trust { while true { break }; n+=1; _=*p; break }\n *p\n", [
        ("E130", 5, 3)]
    yield "trust_return", borrowed + " n+=1\n defer { _=*p }\n trust { return 1 }\n", [("E130", 5, 13)]
    yield "trust_frame", "f() *uint:\n n=1\n trust { return &n }\n", [("E122", 3, 10)]

    # The break carries the replacement. Only the conditional loop has a zero-iteration exit.
    for guard, expected in (("true", []), ("ready", [("E123", 8, 2)])):
        yield "reset_on_break_" + guard, f"""struct Ticket: n uint
Ticket.close(): n=0
read(t Ticket,ready bool) uint:
 saved=t
 while {guard}:
  t=Ticket{{saved.n}}
  break
 t.n
""", expected

    # The post-check sees the binding after body defers and before its implicit close.
    yield "repair", _BOUND_WHILE + "  defer x=Leaf{i}\n  x.close()\n  continue\n", []
    yield "close", _BOUND_WHILE + "  defer x.close()\n  continue\n", [("E123", 10, 23)]

    # A temporary close makes each evaluated invariant observable through the loan of g.
    prefix = """mut g=0
struct Temp: n uint
Temp.close() uses state: g+=1
check() uses state:
 p=&g
"""
    # Cleanup of the inner owner precedes the untrusted defer. Both jump sites cross the boundary.
    yield "trust_drop", prefix + """ while true:
  defer { _=*p }
  trust:
   t=Temp{1}
   if t.n==0: continue
   break
""", [("E130", 7, 14)]
    # Swapping the declarations changes whether the deferred read sees the close.
    before = " defer { _=*p }\n"
    owner = " t=Temp{1}\n"
    stale_defer = [("E130", 6, 13)]
    yield "drop_before_defer", prefix + before + owner, stale_defer
    yield "defer_before_drop", prefix + owner + before, []
    optional = prefix.replace("check()", "check(x ?uint) ?uint")
    yield "trust_try", optional + before + owner + " trust { return x? }\n", stale_defer
    yield "trust_try_reverse", optional + owner + before + " trust { return x? }\n", []
    yield "trust_nested_jumps", prefix.replace("check()", "check(c bool)") + """ while true:
  p=&g
  defer { _=*p }
  if true:
   t=Temp{1}
   trust:
    if c: continue
    break
""", [("E130", 8, 14)]
    stale = [("E130", 7, 5)]
    for name, loop, expected in (
        ("terminal", "for i..0 inv Temp{1}.n==1: break", stale),
        ("filtered_empty", "for i..0 if true inv Temp{1}.n==1: break", []),
        ("reject_filter", "for i..1 if false inv Temp{1}.n==1: break", []),
        ("one_item", "for i..1 if true inv Temp{1}.n==1: break", stale),
        ("one_inclusive", "for i..=0 inv Temp{1}.n==1: break", stale),
        ("empty_inclusive", "for i in 1..=0 inv Temp{1}.n==1: break", []),
        ("descending", "for i in 2..1 if true inv Temp{1}.n==1: break", []),
        ("computed_empty", "for i..(1 - 1) if true inv Temp{1}.n==1: break", []),
        ("computed_descending", "for i in (6/2)..=(2*1) inv Temp{1}.n==1: break", []),
        ("computed_one_inclusive", "for i..=(2%2) inv Temp{1}.n==1: break", stale),
        # Renew the loan after entry to isolate the post-check.
        ("continue", "for i..=0 inv Temp{1}.n==1 { p=&g; continue }", stale),
        ("break", "for i..=0 inv Temp{1}.n==1 { p=&g; break }", []),
    ):
        yield name, prefix + " " + loop + "\n _=*p\n", expected

    yield "named", "const END uint=0\n" + prefix + " for i..END if true inv Temp{1}.n==1: break\n _=*p\n", []
    yield from constant_guards()
    yield from fixed_array_iteration()


def fixed_array_iteration():
    # Element count controls reachability even when every element takes zero bytes.
    escape = """{prefix}f(p *uint, items {array}) *uint:
 n=1
 for _ in items: return &n
 p
"""
    for name, prefix, array, expected in (
        ("empty_array", "", "uint[0]", []),
        ("one_element", "", "uint[1]", [("E122", 3, 18)]),
        ("slice", "", "const []uint", [("E122", 3, 18)]),
        ("zero_byte_elements", "struct Zero: empty byte[0]\n", "Zero[2]", [("E122", 4, 18)]),
    ):
        yield name, escape.format(prefix=prefix, array=array), expected

    body = """mut visits=0
visit() bool uses state:
 visits+=1
 true
f(items uint[0]) uint uses state:
 p=&visits
 for _ in items{tail}
 *p
"""
    yield "empty_array_body", body.format(tail=": visits+=1"), []
    yield "empty_array_filter_and_invariant", body.format(tail=" if visit() inv visit(): break"), []

    yield "empty_array_owning_item", """struct Temp: n uint
Temp.close(): _=n
f(items Temp[0]):
 for it in items: _=it.n
""", [("E123", 4, 2)]

    yield "empty_array_source_read", """f():
 a uint[0]
 b uint[0]
 p=&a
 a=b
 for _ in *p: break
""", [("E130", 6, 12)]

    yield "empty_array_source_effect", """mut visits=0
items(n uint) uint[0] uses state:
 visits+=n
 out uint[0]
 out
f() uint uses state:
 p=&visits
 for _ in items(1): return 0
 *p
""", [("E130", 9, 3)]

    yield "empty_array_source_field_cleanup", """struct Temp: amount uint, items uint[0]
mut visits=0
Temp.close() uses state: visits+=amount
source() Temp:
 z uint[0]
 Temp{amount=3 items=z}
f() uint uses state:
 p=&visits
 for _ in source().items: break
 *p
""", [("E130", 10, 3)]

    yield "empty_array_source_scalar_cleanup", """struct Temp: amount uint
mut visits=0
Temp.close() uses state: visits+=amount
source(amount uint) uint[0]:
 _=amount
 z uint[0]
 z
f() uint uses state:
 p=&visits
 for _ in source(Temp{3}.amount): break
 *p
""", [("E130", 11, 3)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, required=True)
    parser.add_argument("--selfhost", type=Path, required=True)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if os.path.samefile(*binaries):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    total = failures = 0
    with tempfile.TemporaryDirectory(prefix="scfg_inv_", dir=ROOT / "target") as folder:
        for name, source, expected in cases():
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            total += 1
            reports = [shadow(binary, path) for binary in binaries]
            compare(*reports)
            sites = Counter((d["code"], d["primary"]["line"], d["primary"]["col"])
                            for d in reports[0]["findings"])
            first, second = (check(binary, path) for binary in binaries)
            if first != second or first[1] or first[0] != sites or sites != Counter(expected):
                print("FAIL", name, expected, first[:2], second[:2], sites)
                failures += 1
    print(f"Loop invariants passed {total - failures}/{total} paired cases")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
