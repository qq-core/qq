#!/usr/bin/env python3
"""Pair-check scalar reads through inline fields of copied records."""
import argparse
import json
import os
from collections import Counter
from pathlib import Path
import subprocess
import tempfile

from test_scfg_cutover_gate import ROOT, check, signature


def wide_projections():
    def padding(n):
        return ",".join(f"pad{i}" for i in range(n))

    # With unrestricted base-31 digits, [62] and [0, 31] both encoded as 63.
    def record(ty):
        return (f"struct Leaf: {padding(31)} uint, p {ty}\n"
                f"struct Box: child Leaf, {padding(61)} uint, slot {ty}\n")

    owner = record("Item") + "struct Item: n uint\nItem.close(): n=0\nrun(b *Box):\n b.slot.close()\n"
    yield "close_siblings", owner + " b.child.p.close()\n", []
    yield "replace_sibling", owner + " b.child.p=Item{}\n _=b.slot.n\n", [("E123", 7, 2), ("E123", 8, 4)]
    yield "replace_empty_sibling", owner + " b.child.p.close()\n b.child.p=Item{}\n _=b.slot.n\n", [("E123", 9, 4)]
    yield "replace_closed", owner + " b.slot=Item{}\n _=b.slot.n\n", []
    loan = record("uint") + "run(b *Box):\n q=&b.child.p\n"
    yield "borrow_sibling", loan + " b.slot=7\n _=*q\n", []
    yield "borrow_parent", loan + " b.child=Leaf{}\n _=*q\n", [("E130", 6, 5)]
    call = record("uint") + "pair(a,b *uint): *a=*b\nrun(b *Box):\n"
    yield "alias_sibling", call + " pair(&b.slot,&b.child.p)\n", []
    yield "alias_same", call + " pair(&b.slot,&b.slot)\n", [("E132", 5, 2)]
    copy = record("*uint") + """run():
 x uint=7; y uint=3
 z uint=3; w uint=4; b=Box{child=Leaf{p=&z} slot=&w}
 b.slot=&x
 b.child.p=&y
 copy=b.child
"""
    yield "copy_sibling", copy + " x=5\n _=*copy.p\n", []
    yield "copy_stale", copy + " y=5\n _=*copy.p\n", [("E130", 10, 5)]

    group = record("Group") + """struct Item: n uint
Item.close(): n=0
struct Group: items Item[2]
Group.close(): items[0].close()
run():
 b=Box{}
 b.child.p.items[0].close()
"""
    # Each local needs cleanup. Only the parent close also repeats the indexed close.
    cleanup = [("E123", 8, 2)]
    yield "storage_index", group, cleanup
    yield "storage_sibling", group + " b.slot.close()\n", cleanup
    yield "storage_parent", group + " b.child.p.close()\n", [("E123", 10, 2), *cleanup]

    # A deep replacement must distinguish the closed field from a live sibling.
    types = """struct Item: n uint
Item.close(): n=0
struct Leaf: first,other Item
struct Wrap<T>: inner T
"""
    for depth in (7, 8):
        wrappers = depth - 1
        ty = "Wrap<" * wrappers + "Leaf" + ">" * wrappers
        place = "b" + ".inner" * wrappers
        close = f" {place}.first.close()\n"
        read = f" {place}.first.n\n"
        replace = f"{place}.first=Item{{}}\n"
        head = types + f"run(b *{ty}) uint:\n" + close
        yield f"deep_replace_{depth}", head + " " + replace + read, []
        yield f"deep_sibling_{depth}", head + f" {place}.other=Item{{}}\n" + read, [("E123", 7, 2), ("E123", 8, 2)]
        if depth == 8:
            branch = types + f"run(b *{ty},choose bool) uint:\n" + close + " if choose: " + replace
            yield "deep_join_one", branch + read, [("E123", 8, 2)]
            yield "deep_join_both", branch + " else: " + replace + read, []

    # A concrete field beyond bit 63 still participates in a summarized cleanup or write.
    pad = padding(256)
    watch = f"import std/vec\nstruct Watch: {pad} uint, p *vec.Vec<uint>\n"
    use = "f() uses alloc:\n v=vec.new<uint>()\n use g=Watch{p=&v}\n v.close()\n"
    yield "cleanup_reads_wide", watch + "Watch.close(): _=p.len\n" + use, [("E130", 6, 2)]
    yield "cleanup_ignores_wide", watch + "Watch.close(): _=42\n" + use, []
    write = f"struct Row: {pad} uint, n uint\nRow.reset(): n=0\n"
    yield "summary_wide", write + "run(b *Row):\n p=&b.n\n b.reset()\n _=*p\n", [("E130", 6, 5)]


    # The first formal's mask can select a wide inline field without a store path.
    for field in (30, 31, 62, 63):
        code = f"""import std/vec
struct Row: owner *uint, {padding(field - 1)} uint, values vec.Vec<uint>
push(p *Row) uses alloc: p.values.push(1)
build(owner *uint) Row uses alloc:
 row=Row{{=owner values=vec.new<uint>()}}
 push(&row)
 row
"""
        yield f"param0_write_{field}", code, [("E130", 4, 1)] if field == 63 else []

    owners = f"""import std/str
struct Row: other str, {padding(30)} uint, first str
pick(r const *Row) str: r.first
wrap(r const *Row) str: pick(r)
read() uint uses alloc:
 a=str.buf_from("alpha")
 b=str.buf_from("beta")
 row=Row{{other=b.as_str() first=a.as_str()}}
 view=wrap(&row)
"""
    for name, expected in (("a", [("E130", 11, 2)]), ("b", [])):
        yield f"param0_return_{name}", owners + f" {name}.clear()\n view.len\n", expected

    # A write to the selected field still invalidates an older view of that field.
    for field, expected in (("first", [("E130", 8, 2)]), ("other", [])):
        code = f"""import std/str
struct Row: {padding(31)} uint, first,other str.Buf
push(p *Row) uses alloc: p.{field}.push("!")
read() uint uses alloc:
 row=Row{{first=str.buf_from("hello") other=str.buf_new()}}
 view=row.first.as_str()
 push(&row)
 view.len
"""
        yield f"param0_view_{field}", code, expected


def stale_siblings():
    # The pointer write and the owner write invalidate different copies of the same loan.
    head = """struct T: n uint
struct Row: p *uint,ok bool
Row.read() uint: *p
f():
 t=T{1}
 r=Row{&t.n,true}
 *r.p=2
 t.n=3
"""
    yield "stale_flag", head + " _=r.ok\n", []
    yield "stale_owner_flag", head.replace("t.n=3", "t=T{3}") + " _=r.ok\n", []
    yield "stale_branch", head.replace("*r.p=2", "if t.n==1: *r.p=2") + " _=r.ok\n", []
    yield "stale_same", head + " _=r.ok; _=*r.p\n", [("E130", 9, 13)]
    yield "stale_whole", head + " copy=r; _=copy.ok\n", [("E130", 9, 7)]
    yield "stale_method", head + " _=r.read()\n", [("E130", 9, 4)]


def mixed_siblings():
    yield from stale_siblings()
    head = """struct Row: text str, ok bool, p *uint
Row.read() uint: *p
run(text str) uint:
 v=0
 row=Row{text,true,&v}
 v+=1
"""
    yield "mixed_bool", head + " if row.ok: return 1\n 0\n", []
    yield "mixed_same_line", head + " _=row.ok; *row.p\n", [("E130", 7, 13)]
    yield "mixed_receiver", head + " row.read()\n", [("E130", 7, 2)]
    yield "mixed_value", head + " copy=row\n *copy.p\n", [("E130", 7, 7), ("E130", 8, 3)]
    yield "mixed_deref", """struct Row: text str, ok bool, p *bool
run(text str) bool:
 v=true
 row=Row{text,true,&v}
 v=false
 row.ok&&*row.p
""", [("E130", 6, 11)]
    # A uint field can be the address of the very same local.
    yield "mixed_bits", """struct Row: text str, bits uint, p *uint
run(text str) uint uses mem:
 v=0
 p=&v
 row=Row{text,p as uint,p}
 v+=1
 q=row.bits as *uint
 *q
""", [("E130", 7, 4)]


def metadata_reads():
    stale = """import std/str
f() uint uses alloc:
 b=str.buf_from("x")
 v=b.as_str()
 b.push("more")
"""
    yield "stale_layout", stale + " v.size+v.align\n", []
    yield "stale_length", stale + " v.len\n", [("E130", 6, 2)]
    yield "closed_layout", """import std/str
f() uint uses alloc:
 b=str.buf_from("x")
 b.close()
 assert(b.has_close)
 b.size+b.align
""", []
    yield "closed_size_field", """struct Item: size uint
Item.close(): _=size
f() uint:
 v=Item{7}
 v.close()
 v.size
""", [("E123", 6, 2)]


def cases():
    yield from copied_pointer_descendants()
    yield from metadata_reads()
    yield from wide_projections()
    yield from mixed_siblings()
    head = """import std/vec
struct Inner: n uint, text str
struct Row: inner Inner
struct Ctx: rows Vec<Row>
append(ctx *Ctx) uses alloc: ctx.rows.push(Row{Inner{7,"next"}})
f(ctx *Ctx,i uint) uint uses alloc mem:
"""
    body = " append(ctx)\n row.inner.n\n"
    yield "nested_snapshot", head + " row=ctx.rows[i]\n" + body, []
    yield "nested_pointer", head + " row=ctx.rows.ref(i)\n" + body, [("E130", 9, 2)]
    yield "nested_address", head + " row=ctx.rows[i]\n append(ctx)\n p=&row.inner.n\n *p\n", []
    flat = head.replace("struct Inner: n uint, text str\nstruct Row: inner Inner", "struct Row: n uint, text str")
    flat = flat.replace('Row{Inner{7,"next"}}', 'Row{7,"next"}')
    yield "flat_snapshot", flat + " row=ctx.rows[i]\n" + body.replace(".inner", ""), []
    store = flat.replace(" uint uses alloc mem:", " uses alloc mem:")
    yield "store_snapshot", store + " row=ctx.rows[i]\n append(ctx)\n row.n=2\n", []
    yield "increment_copy", store + " v=ctx.rows[i]\n row=v\n append(ctx)\n row.n++\n", []
    yield "store_pointer", store + " row=ctx.rows.ref_mut(i)\n append(ctx)\n row.n=2\n", [("E130", 8, 2)]
    head = """struct Row: a *uint,c uint
f():
 x=1
 r=Row{&x,4}
 p=&r.c
 x=2
"""
    # A stale sibling does not obstruct the store. Its own use and the previous address still fail.
    yield "increment_sibling", head + " r.c++\n _=*r.a\n _=*p\n", [("E130", 8, 5), ("E130", 9, 5)]
    yield "compound_stale_rhs", head + " r.c+=*r.a\n", [("E130", 7, 8)]
    nested = head.replace("struct Row: a *uint,c uint", "struct Leaf: n uint\nstruct Row: a *uint,c Leaf")
    nested = nested.replace("Row{&x,4}", "Row{&x,Leaf{4}}").replace("p=&r.c", "p=&r.c.n")
    yield "nested_store", nested + " r.c.n=3; _=*r.a\n _=*p\n", [("E130", 8, 14), ("E130", 9, 5)]
    receiver = """import std/vec
struct Row: values vec.Vec<uint>, label str
append(r *Row) uses alloc: r.values.push(7)
Row.update() uses alloc: append(self)
run(r,other *Row,x str) uses alloc mem:
 p=r.values.as_slice()
"""
    stale = " r.label=x\n r.update()\n _=p[0]\n"
    yield "receiver_sibling", receiver + stale, [("E130", 9, 4)]
    rebound = " q=r\n q.label=x\n q=other\n q.update()\n _=p[0]\n"
    yield "receiver_rebound", receiver + rebound, []
    yield "retained_view", """import std/vec
struct Row: n uint, values []uint
f() uint uses alloc mem:
 use source=vec.new<uint>()
 source.push(7)
 use rows=vec.new<Row>()
 rows.push(Row{1,source.as_slice()})
 row=rows[0]
 source.push(8)
 row.values[0]
""", [("E130", 10, 2)]
    yield "closed_field", """struct Inner: n uint
Inner.close(): n=0
struct Row: inner Inner
f() uint:
 row=Row{Inner{7}}
 row.inner.close()
 row.inner.n
""", [("E123", 7, 2)]

    # A pointer inside a record can be retargeted independently of the root.
    link = "struct Item: n uint\nItem.close(): n=0\nstruct Pair: item Item\nstruct Link: p *Pair\n"
    yield "replace_retargeted", link + "run(b *Link,c *Pair):\n b.p.item.close()\n b.p=c\n b.p.item=Item{}\n", [("E123", 8, 2)]
    inline = link.replace("p *Pair", "p Pair") + "run(b *Link,c bool):\n if c: b.p.item.close()"
    yield "replace_one_arm", inline + "\n b.p.item=Item{}\n", [("E123", 7, 2)]
    yield "replace_both_arms", inline + " else: drop_val(&b.p.item)\n b.p.item=Item{}\n", []

    # A long common prefix can exhaust the key before the differing leaf.
    head = "struct Item: n uint\nItem.close(): n=0\nstruct P0: first,other Item\n"
    head += "".join(f"struct P{i+1}: inner P{i}\n" for i in range(6))
    for depth, target in ((5, "first"), (6, "other")):
        path = "b." + "inner." * depth
        body = f"run(b *P{depth}):\n {path}first.close()\n {path}{target}=Item{{}}\n _={path}first.n\n"
        expected = [] if target == "first" else [("E123", 12, 2), ("E123", 13, 4)]
        yield f"deep_replace_{target}", head + body, expected
        if target == "first":
            opposite = body.replace("first=Item", "other=Item")
            yield "deep_replace_sibling", head + opposite, [("E123", 12, 2), ("E123", 13, 4)]
            both = opposite.replace(f" {path}other=", f" {path}other.close()\n {path}other=")
            yield "deep_replace_empty_sibling", head + both, [("E123", 14, 4)]


def copied_pointer_descendants():
    types = """import std/vec
struct Table: stable uint, recent uint, history Vec<uint>
struct Wrapper: table *Table, count uint
"""
    read = "read(w *Wrapper) uint uses alloc panic:\n cached=w.table\n"
    write = " w.table.history.push(1)\n"
    yield "copied_pointer_scalar", types + read + write + " cached.stable\n", []
    view = " saved=cached.history[..]\n"
    yield "copied_pointer_fresh_view", types + read + write + view + " saved[0]\n", []
    yield "copied_pointer_stale_view", types + read + view + write + " saved[0]\n", [("E130", 8, 2)]
    close = "Table.close() uses alloc: history.close()\n"
    yield "copied_pointer_close", types + close + read + write + " w.table.close()\n cached.stable\n", [("E130", 9, 2)]


def check_ir_and_transfer(binary):
    source = ROOT / "selfhost/src/scfg_sum_transfer_test.qq"
    process = subprocess.run(
        [binary, "test", "-t", "interp", "--no-cache", "--json", source],
        cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")), capture_output=True, text=True, timeout=90,
    )
    report = json.loads(process.stdout)
    if process.returncode or (report.get("total"), report.get("passed")) != (5, 5):
        raise AssertionError((binary, "SCFG slot and transfer tests failed", report, process.stderr))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    compilers = args.stage0.resolve(), args.selfhost.resolve()
    if compilers[0].samefile(compilers[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    for binary in compilers:
        check_ir_and_transfer(binary)
    (ROOT / "target").mkdir(exist_ok=True)
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_scalar_fields_", dir=ROOT / "target") as folder:
        for name, source, expected in cases():
            total += 1
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            first, second = (check(binary, path) for binary in compilers)
            local, imported, rows = first
            if name == "stale_length":
                # Only the selfhost rechecks and publishes this edit.
                raw, = rows.elements()
                row = json.loads(raw)
                if "validated" in row or "suggest" in row:
                    raise AssertionError(row)
                replacement = 'saved_len uint=v.len\n b.push("more")\n saved_len'
                row.update(validated=True, suggest=dict(p=[72, 93], s=replacement))
                first = local, imported, signature([row], path.parent)
            if first != second or imported or local != Counter(expected):
                print(f"FAIL {name}", first[:2], second[:2], "expected", expected)
                continue
            passed += 1
    print(f"Scalar fields passed {passed}/{total} paired cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
