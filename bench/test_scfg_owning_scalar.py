#!/usr/bin/env python3
"""Check scalar reads, short-circuit comparisons and cleanup on terminating operands."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

from test_scfg_cutover_gate import ROOT, check
from scfg_test_args import matching_results, parse_compilers


def owning_scalar_reads():
    prefix = """import std/str
struct Inline: ok bool, view str
struct Record: own str.Buf, {fields}
Record.close() uses alloc: own.close()
f() {result} uses alloc:
 b=str.buf_from("x")
 use r=Record{{str.buf_from("storage"),{values}}}
 b.push("y")
 {read}
"""
    direct = {"fields": "ok bool, view str", "values": "true,b.as_str()"}
    yield "owning_bool_sibling", prefix.format(**direct, result="bool", read="r.ok"), []
    yield "owning_bool_nested", prefix.format(fields="inline Inline", values="Inline{true,b.as_str()}",
                                               result="bool", read="r.inline.ok"), []
    yield "owning_stale_view", prefix.format(**direct, result="uint", read="r.view.len"), [("E130", 9, 2)]

    owner = "struct Record: ok bool\nRecord.close(): _=ok\n"
    yield "closed_owning_bool", owner + "f() bool:\n r=Record{true}\n r.close()\n r.ok\n", [("E123", 6, 2)]
    moved = owner + "consume(r Record): r.close()\nf() bool:\n r=Record{true}\n consume(r)\n r.ok\n"
    yield "moved_owning_bool", moved, [("E123", 7, 2)]
    yield "closed_nested_owner_bool", """struct Child: ok bool
Child.close(): _=ok
struct Owner: child Child
Owner.close(): child.close()
read() bool:
 r=Owner{Child{true}}
 r.child.close()
 r.child.ok
""", [("E123", 8, 2)]
    yield "borrowed_payload_bool", owner + """enum Slot: Full(Record), Empty
f(p *Slot) bool:
 match p:
  Full(r):
   *p=Slot.Empty
   return r.ok
  Empty: return false
""", [("E123", 7, 4), ("E130", 8, 11)]


def comparisons():
    for name, expr, expected in (
        ("membership_skips_read", "ZERO in ZERO,*p", []),
        ("membership_reads_item", "ZERO in ONE,*p", [("E130", 7, 15)]),
        ("chain_skips_read", "ONE<ZERO<*p", []),
        ("chain_reads_operand", "ZERO<ONE<*p", [("E130", 7, 12)]),
    ):
        yield name, expected, f"""const ZERO uint=0
const ONE uint=1
f() bool:
 n uint=1
 p=&n
 n=2
 {expr}
"""
    yield "comparison_conditional_mutation", [("E130", 20, 3)], """const ZERO uint=0
const ONE uint=1

membership() bool:
 n uint=1
 p=&n
 _=(ZERO in (ZERO,(if true { n=2; ONE } else { ONE })))
 *p!=0

chain() bool:
 n uint=1
 p=&n
 _=ONE<ZERO<(if true { n=2; ONE } else { ONE })
 *p!=0

maybe_mutation(x uint) bool:
 n uint=1
 p=&n
 _=(ZERO in (x,(if true { n=2; ONE } else { ONE })))
 *p!=0
"""
    yield "comparison_narrow_widths", [], """const ZERO byte=0
const ONE u16=1
membership(x uint) bool:
 n uint=1
 p=&n
 n=2
 ZERO in (x,ZERO,*p)
chain(x uint) bool:
 n uint=1
 p=&n
 n=2
 x<ONE<ZERO<*p
"""
    yield "comparison_temporary_cleanup", [("E130", 16, 21), ("E130", 20, 3)], """mut closed=0
struct Temp: n uint
Temp.close() uses state: closed+=n
const ZERO uint=0
const ONE uint=1
member_skipped() uint uses state:
 p=&closed
 _=(ZERO in (ZERO,Temp{ONE}.n))
 *p
chain_skipped() uint uses state:
 p=&closed
 _=(ONE<ZERO<Temp{ONE}.n)
 *p
member_before_next(x uint) bool uses state:
 p=&closed
 x in (Temp{ONE}.n,*p)
chain_reachable() uint uses state:
 p=&closed
 _=(ZERO<ONE<Temp{ONE}.n)
 *p
"""
    # A returning operand can leave a temporary behind only on the taken edge.
    prefix = """mut closed=0
struct Temp: n uint
Temp.close() uses state: closed+=n
accept(prev uint,result bool) bool: result
f(x uint) bool uses state:
 p=&closed
"""
    end = "(Temp{1}.n + trust { return false; 0 as uint })"
    for name, expr, expected in (
        ("return_last", f"x<1<{end}", []),
        ("return_before_tail", f"x in (1,{end},2)", []),
        ("outer_operand", f"accept(Temp{{1}}.n, x in (1,{end}))", [("E130", 8, 3)]),
    ):
        yield name, expected, prefix + f" _=({expr})\n *p!=0\n"
    # On the return edge the completed owner closes before the deferred read.
    for name, expr, expected in (
        ("defer_return", f"x<1<{end}", [("E130", 7, 13)]),
        ("defer_skip", f"1 in (1,{end})", []),
        ("defer_unreached", "x in (1,(trust { return false; 0 as uint } + Temp{1}.n))", []),
    ):
        yield name, expected, prefix + " defer { _=*p }\n" + f" _=({expr})\n false\n"
    for name, expr, col in (
        ("chain_cleans_head", "Temp{1}.n<x<*p", 15),
        ("chain_cleans_middle", "x<Temp{1}.n<*p", 15),
        ("membership_cleans_head", "Temp{1}.n in (*p,1)", 17),
    ):
        yield name, [("E130", 6, col)], f"""mut closed=0
struct Temp: n uint
Temp.close() uses state: closed+=n
f(x uint) bool uses state:
 p=&closed
 {expr}
"""
    for name, expr in (
        ("membership_continues_after_skipped_return", "(x in (ZERO,(if true: return false else: ZERO)))"),
        ("chain_continues_after_skipped_return", "x<ZERO<(if true: return false else: ZERO)"),
    ):
        yield name, [("E130", 7, 3)], f"""const ZERO uint=0
f(x uint) bool:
 n uint=1
 p=&n
 _={expr}
 n=2
 *p!=0
"""


def terminating_operands():
    stale = "f({params}):\n n=0\n p=&n\n n+=1\n"
    for branch in ("if", "while"):
        for cond in ("return; false", "flag"):
            live = cond == "flag"
            name = f"{branch}_{'live' if live else 'return'}_condition"
            prefix = stale.format(params="flag bool" if live else "")
            yield name, prefix + f" {branch} trust {{ {cond} }}: return\n _=*p\n", [("E130", 6, 5)] if live else []

    prefix = """swap(a,b *uint):
 t=*a
 *a=*b
 *b=t
f(s []uint,i,j uint,flag bool):
 if flag: return
"""
    for name, cond, expected in (("returning_elif", "trust { return; false }", []),
                                 ("live_elif", "flag", [("E132", 8, 8)])):
        yield name, prefix + f" elif {cond}: return\n else: swap(&s[i],&s[j])\n", expected

    loop = """f():
 n=0
 p=&n
 while true:
  n+=1
  if trust {{ {transfer}; false }}: {dead}
 _=*p
"""
    yield "break_condition", loop.format(transfer="break", dead="return"), [("E130", 7, 5)]
    yield "continue_condition", loop.format(transfer="continue", dead="break"), []

    projected = """struct Item: n uint
Item.close(): _=n
enum Entry: Some(Item),Empty
f(items []Entry,i uint):
 match items[{index}]:
  .Some(item): _=item.n
  .Empty: return
"""
    yield "returning_match_index", projected.format(index="trust { return; 0 }"), []
    yield "live_match_index", projected.format(index="i"), [("E123", 5, 8)]

    cleanup = """mut g uint=0
struct Temp: n uint
Temp.close() uses state: g+=1
f(flag,other bool) uint uses state:
 p=&g
 n=if flag {{ 1 }} elif {cond} {{ Temp{{1}}.n }} else {{ 0 }}
 n+*p
"""
    yield "returning_elif_cleanup", cleanup.format(cond="trust { return 2; false }"), []
    yield "live_elif_cleanup", cleanup.format(cond="other"), [("E130", 7, 5)]

    yield "returning_condition_defer", """f():
 n=0
 p=&n
 defer { _=*p }
 n+=1
 if trust { return; false }: return
""", [("E130", 4, 13)]


def terminating_cleanup():
    # A cleanup mutates the borrowed global only when its operand is reached.
    owner = """mut g uint=0
struct Item: n uint
Item.close() uses state: g+=1
"""
    enum = """enum Entry: Some(Item),Empty
Entry.close() uses state: g+=1
entry(x Item) Entry uses state: .Some(x)
"""
    body = """f(flag bool{params}) {result} uses state:
 p=&g
 n=if flag {{ {value} }} else {{ 1 }}
 n+*p
"""
    try_defs = owner + "join(a,b uint) uint: a+b\n"
    for suffix, operand in (("return", "trust { return 0; v }"), ("live", "v")):
        value = f"join(({operand})?, Item{{2}}.n)"
        source = try_defs + body.format(params=",v ?uint", result="?uint", value=value)
        expected = [] if suffix == "return" else [("E130", source.count("\n"), 5)]
        yield f"try_{suffix}_cleanup", source, expected

    for name, definitions, layout, operand in (
        ("call", "join(a,b uint) uint: a+b\n", "join({operand}, Item{2}.n)", "1"),
        ("coalesce", "opt(x uint) ?uint: x\n", "{operand} ?? Item{2}.n", "opt(0)"),
        ("match", "", "match {operand} { 0: Item{2}.n; _: 3 }", "0"),
        ("enum", enum, "match {operand} { .Some(x): x.n; .Empty: 0 }", "entry(Item{2})"),
    ):
        for suffix, stops in (("live", False), ("return", True)):
            first = f"trust {{ return 0; {operand} }}" if stops else operand
            value = layout.replace("{operand}", first)
            source = owner + definitions + body.format(params="", result="uint", value=value)
            expected = [] if stops else [("E130", source.count("\n"), 5)]
            yield f"{name}_{suffix}_cleanup", source, expected


def loop_jump_cleanup():
    prefix = """mut closed=0
struct Temp: n uint
Temp.close() uses state: closed+=n
opt(n uint) ?uint: n
f(flag bool) uint uses state:
 p=&closed
"""
    for jump in ("break", "continue"):
        exit_expr = f"trust {{ {jump}; 0 as uint }}"
        value = f"(Temp{{1}}.n + {exit_expr})"
        for name, stmt in (
            ("if", f"if {value}==0: break"),
            ("while", f"while {value}==0: break"),
            ("logical", f"_=({value}==0 && flag)"),
            ("optional", f"_=opt({value}) ?? 1"),
            ("bound", f"for _..{value}: break"),
            ("membership", f"_=(1 in ({value},2))"),
            ("chain", f"_=(0<{value}<2)"),
        ):
            source = prefix + f" for _..2:\n  {stmt}\n *p\n"
            yield f"{jump}_{name}_drop", source, [("E130", 9, 3)]
        # Only completed operands drop on the jump, before the loop's defers.
        for order, expr, expected in (
            ("earlier", value, [("E130", 8, 14)]),
            ("later", f"({exit_expr} + Temp{{1}}.n)", []),
        ):
            source = prefix + f" for _..2:\n  defer {{ _=*p }}\n  if {expr}==0: break\n 0\n"
            yield f"{jump}_{order}_defer", source, expected
        # A scalar field has already been copied before the inner loop runs.
        body = f" n=Temp{{1}}.n + trust {{ for _..2 {{ {jump} }}; *p }}\n n+*p\n"
        yield f"{jump}_after_scalar_copy", prefix + body, [("E130", 8, 5)]


def scalar_projection_order():
    before = """mut total uint=0
struct Count: n uint
Count.close() uses state: total+=n
struct Inline: count Count
plus(a,b uint) uint: a+b
f() uint uses state:
 p=&total
"""
    for name, expr in (
        ("field_left", "Count{3}.n + *p"),
        ("field_right", "*p + Count{3}.n"),
        ("field_arg", "plus(Count{3}.n,*p)"),
        ("field_nested", "Inline{Count{3}}.count.n + *p"),
        ("field_later_arg", "plus(*p,Count{3}.n)"),
    ):
        expected = [] if expr.index("*p") < expr.index("Count") else [("E130", 8, expr.index("*p") + 3)]
        yield name, before + " " + expr + "\n", expected


def cases():
    yield from scalar_projection_order()
    yield from loop_jump_cleanup()
    yield from owning_scalar_reads()
    for name, expected, source in comparisons():
        yield name, source, expected
    yield from terminating_operands()
    yield from terminating_cleanup()

    # Only a target that returns on every path skips the optional test and RHS cleanup.
    returning_target = """mut state uint=0
struct Item: n uint
Item.close() uses state: state+=1
struct Slot: value ?uint
f(stop bool,p *?uint,slots *Slot[1]) uint uses state:
 loan=&state
"""
    for label, action in (("returns", "return 0"), ("maybe_returns", "if stop: return 0")):
        for target, place in (("pointer", f"*(trust {{ {action}; p }})"),
                              ("indexed_field", f"(*slots)[trust {{ {action}; 0 }}].value")):
            body = f" {place} ??= Item{{2}}.n\n *loan\n"
            expected = [("E130", 8, 3)] if label == "maybe_returns" else []
            yield f"{target}_{label}", returning_target + body, expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    binaries, mode = parse_compilers(parser)
    (ROOT / "target").mkdir(exist_ok=True)
    failed = 0
    with tempfile.TemporaryDirectory(prefix="scfg_scalar_", dir=ROOT / "target") as folder:
        for total, (name, source, expected) in enumerate(cases(), start=1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            results = [check(binary, path) for binary in binaries]
            first = results[0]
            if not matching_results(results) or first[0] != Counter(expected) or first[1]:
                print(f"FAIL {name}", [item[:2] for item in results], "expected", expected)
                failed += 1
    print(f"Scalar reads and operand cleanup passed {total - failed}/{total} {mode} cases")
    return int(failed != 0)


if __name__ == "__main__":
    raise SystemExit(main())
