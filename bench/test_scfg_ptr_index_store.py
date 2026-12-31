#!/usr/bin/env python3
"""Check pointer-index writes and pointer offset evaluation in both SCFG solvers."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

from cases.store_alias import CASES
from test_scfg_cutover_gate import ROOT, check
from scfg_test_args import matching_results, parse_compilers


def offset_cases():
    matrix = {c.name: c.code for c in CASES}
    for name, col in (("add", 7), ("sub", 14), ("call", 9)):
        yield "offset_" + name, matrix["store_alias_offset_" + name], [("E132", 8, col)]
    yield "scalar_offset", matrix["store_alias_scalar_offset"], []
    head, _ = matrix["store_alias_offset_add"].split("  _=p+")
    for name, expr, col in (
        ("field", "_=b.ptr+grow(&b)", 11),
        ("alias", "alias=&b; _=p+grow(alias)", 17),
        ("cast", "_=(p as *byte)+grow(&b)", 18),
        ("nested", "_=p+(grow(&b)+1)", 8),
        ("late", "_=p+(1+grow(&b))", 10),
        ("branch", "_=p+(if b.len>1: grow(&b) else: 0)", 20),
        ("sibling", 'c=str.repeat("x",16); _=p+grow(&c)', 0),
        ("integer", "_=b.len+grow(&b)", 0),
        ("length", "_=p+b.len", 0),
    ):
        yield "offset_" + name, head + f"  {expr}\n", [("E132", 8, col)] if col else []
    untrusted = head.replace("paint() uses alloc:", "paint() uses alloc mem:").replace(" trust:\n  p=", " p=")
    yield "offset_mem", untrusted + " _=p+grow(&b)\n", [("E132", 7, 6)]
    yield "earlier_mutation", untrusted + " _=grow(&b); _=p+1\n", [("E130", 7, 16)]


def saved_vector_cases():
    decl = """import std/vec
struct Table: names Vec<uint>, ids Vec<uint>
struct Outer: tab *Table, n uint
grow(o *Outer,v uint) uses alloc: o.tab.names.push(v)
"""
    body = """read(o *Outer,b bool) uint uses alloc:
 t=o.tab
 p=&t.names[0]
 grow(v=1,o=o)
 *p
"""
    stale = [("E130", 9, 3)]
    yield "saved_vector", decl + body, stale
    yield "saved_vector_branch", decl + body.replace("[0]", "[if b: 0 else: 1]"), stale
    yield "saved_vector_sibling", decl + body.replace("t.names", "t.ids"), []
    yield "saved_vector_inline", decl + body.replace("t.names", "o.tab.ids"), []
    yield "saved_vector_handle", decl + body.replace(" *p", " t.names.len"), []
    yield "saved_vector_local", decl + body.replace("grow(v=1,o=o)", "t.names.push(1)"), stale
    both = decl.replace(" o.tab.names.push(v)", "\n o.tab.names.push(v)\n o.tab.ids.push(v)")
    yield "saved_vector_both", both + body.replace("t.names", "t.ids"), [("E130", 11, 3)]
    twin = decl.replace("n uint", "alt *Table")
    yield "saved_vector_possible_alias", twin + body.replace("t=o.tab", "t=o.alt"), stale


def assignment_cases():
    head = """import std/vec
bump(a *Vec<uint>) uint uses alloc { a.push(9); 0 }
f(x,y *Vec<uint>) uses alloc:
"""
    for name, body, line in (
        ("direct", "x[bump(x)]=1", 4),
        ("compound", "x[1+bump(x)]+=1", 4),
        ("alias", "p=x\n p[bump(x)]=1", 5),
        ("slice", "s=x[..]\n s[bump(x)]=1", 5),
        ("other_slice", "s=x[..]\n s[bump(y)]=1", 0),
        ("before_base", "i=bump(x)\n x[i]=1", 0),
        ("step", "x[bump(x)]++", 4),
    ):
        yield "store_index_" + name, head + f" {body}\n", [("E132", line, 2)] if line else []
    optional = head.replace("Vec<uint>", "Vec<?uint>")
    yield "optional_index", optional + " x[bump(x)] ??= 1\n", [("E132", 4, 2)]
    method = """import std/vec
struct Table: rows Vec<uint>,pos uint
Table.mark() uint uses alloc { rows.push(4); 0 }
Table.put() uses alloc:
 rows[self.mark()]=1
"""
    yield "method_index", method, [("E132", 5, 2)]
    yield "method_other_field", method.replace("rows.push(4)", "pos++"), []

    for label, ty, init, field in (("slot", "Row", "Row{0}", ""), ("field", "Item", "Item{Row{0}}", ".row")):
        owner = f"""import std/vec
struct Row: n uint
Row.close(): n=0
struct Item: row Row
make(a *Vec<{ty}>) Row uses alloc {{ a.clear(); Row{{1}} }}
f() uses alloc:
 use x=vec.new<{ty}>()
 use y=vec.new<{ty}>()
 x.push({init})
"""
        for arg in ("x", "y"):
            body = f" x[0]{field}=make(&{arg})\n"
            yield f"move_index_{label}_{arg}", owner + body, [("E132", 10, 2)] if arg == "x" else []


def projected_scalar_cases():
    for label, write in (
        ("add", "*pair.x+=1"),
        ("increment", "*pair.x++"),
        ("index", "pair.x[0]=1"),
        ("indexed_add", "pair.x[0]+=1"),
        ("copied_index", "copy=pair.x\n copy[0]++"),
    ):
        for owner in ("first", "second"):
            source = f"""mut first=[1,2]
mut second=[3,4]
struct Pair: x,y *uint
update(pair *Pair) uint uses mem state:
 pair.x=&first[0]
 pair.y=&second[0]
 saved={owner}[..]
 {write}
 saved[0]
"""
            expected = [("E130", len(source.splitlines()), 2)] if owner == "first" else []
            yield f"projected_scalar_{label}_{owner}", source, expected


def pending_field_cases():
    # Reading the reserved field is allowed until the assignment takes effect.
    fields = "struct Cell: x,y uint\nstruct Pair: a,b Cell\n"
    setup = "run() uint:\n v=Pair{}\n"
    work = "work(p *Pair) uint:\n edit(&p.a)\n p.b=Cell{}\n p.a.x\n"
    for field in ("x", "y"):
        helper = fields + f"edit(q *Cell): q.{field}=1\n" + work
        src = helper + setup + " v.a.x=work(&v)\n v.a.x\n"
        yield f"pending_{field}", src, [("E132", len(src.splitlines()) - 1, 2)] if field == "x" else []
        if field == "y":
            # An active mutable argument also conflicts with a read.
            store = "store(x *uint,n uint) uint:\n *x=n\n n\n"
            live = helper + store + setup + " store(&v.a.x,work(&v))\n"
            yield "pending_live", live, [("E132", len(live.splitlines()), 2)]
            same = "same(p *Pair) uint:\n p.a.x=2\n 0\n"
            deep = helper + same + setup + " v.a.x=work(&v)+(same(&v)" + "+1" * 16 + ")\n v.a.x\n"
            yield "pending_deep", deep, [("E132", len(deep.splitlines()) - 1, 2)]
    for field in ("a", "b"):
        parent = fields + f"work(p *Pair) uint:\n p.{field}=Cell{{}}\n 7\n"
        src = parent + "run(v *Pair) uint:\n v.a.x=work(v)\n v.a.x\n"
        yield f"pending_parent_{field}", src, [("E132", len(src.splitlines()) - 1, 2)] if field == "a" else []
    loop = "work(p *Pair) uint:\n p.b=Cell{}\n t=Pair{}\n q=&t\n i=0\n while i<2:\n  q.a.x=1\n  q=p\n  i++\n 3\n"
    src = fields + loop + setup + " v.a.x=work(&v)\n v.a.x\n"
    yield "pending_loop", src, [("E132", len(src.splitlines()) - 1, 2)]


def cases(*, selfhost_only=False):
    if selfhost_only:
        yield from pending_field_cases()
        yield from projected_scalar_cases()
    yield from assignment_cases()
    yield from offset_cases()
    yield from saved_vector_cases()
    yield "pointee_write", """f() uint uses mem:
 a=1
 p=&a
 v=&p[0]
 p[0]=9
 *v
    """, [("E130", 6, 3)]
    yield "alias_write", """f() uint uses mem:
 a=1
 p=&a
 q=p
 v=&q[0]
 p[0]=9
 *v
    """, [("E130", 7, 3)]
    yield "field_pointer_write", """struct H: p *uint
f() uint uses mem:
 a=1
 h=H{p=&a}
 v=&h.p[0]
 h.p[0]=9
 *v
    """, [("E130", 7, 3)]
    yield "raw_backing_rebind", """struct Buffer: ptr *byte,len uint
Buffer.backing() const *byte: ptr
Buffer.copy_bytes(data const *byte,n uint) uses mem:
 if n>1: data=backing()
 out=ptr+len
 for i..n { v=data[i]; out[i]=v }
""", []
    yield "raw_backing_siblings", """struct Table: first,second *uint
Table.f(i uint) uint uses mem:
 a=first+1
 b=second+1
 a[i]=1
 b[i]
""", []
    yield "explicit_address_or_raw_backing", """struct Table: ptr *uint
Table.update(choose_local bool) uint uses mem:
 n=1
 p=if choose_local: &n else: ptr
 v=&n
 p[0]=9
 *v
""", [("E130", 7, 3)]
    yield "snapshot", """f() uint uses mem:
 a=1
 p=&a
 x=p[0]
 p[0]=9
 x
""", []
    yield "no_write", """f() uint uses mem:
 a=1
 p=&a
 v=&p[0]
 *v
""", []
    yield "nested_pointer_field_write", """struct Cell: n,spare uint
struct Box: p *Cell
f() uint uses mem:
 a=Cell{1,2}
 b=Box{&a}
 v=&a.spare
 b.p[0].spare=9
 *v
""", [("E130", 8, 3)]
    yield "pointer_field_sibling", """struct Cell: n,spare uint
struct Box: p *Cell
f() uint uses mem:
 a=Cell{1,2}
 b=Box{&a}
 v=&a.n
 b.p[0].spare=9
 *v
""", []
    yield "dynamic_pointer_index", """struct Cell: n,spare uint
struct Box: p *Cell
f(i uint) uint uses mem:
 a=Cell{1,2}
 b=Box{&a}
 v=&a.n
 b.p[i].spare=9
 *v
""", [("E130", 8, 3)]
    yield "nonzero_pointer_index", """struct Cell: n,spare uint
struct Box: p *Cell
f() uint uses mem:
 a=Cell{1,2}
 b=Box{&a}
 v=&a.n
 b.p[1].spare=9
 *v
""", [("E130", 8, 3)]
    yield "alias_pointer_field_sibling", """struct Cell: n,spare uint
struct Box: p *Cell
f() uint uses mem:
 a=Cell{1,2}
 b=Box{&a}
 q=b.p
 v=&a.n
 q[0].spare=9
 *v
""", []
    yield "alias_pointer_field_write", """struct Cell: n,spare uint
struct Box: p *Cell
f() uint uses mem:
 a=Cell{1,2}
 b=Box{&a}
 q=b.p
 v=&a.spare
 q[0].spare=9
 *v
""", [("E130", 9, 3)]
    from cases.iteration import CASES as loops
    merged = next(c.code for c in loops if c.name == "iteration_param_merge")
    yield "vector_field_merge", merged, [("E130", 6, 2)]
    yield "vector_field_sibling", merged.replace("q.hashes[i]+=", "q.slots[i]="), []
    yield "pointer_chain_write", """f() uint uses mem:
 a=1
 p=&a
 pp=&p
 v=&*p
 pp[0][0]=9
 *v
    """, [("E130", 7, 3)]
    yield "pointer_chain_sibling_field", """struct Cell: n,spare uint
f() uint uses mem:
 a=Cell{1,2}
 p=&a
 pp=&p
 v=&a.n
 pp[0][0].spare=9
 *v
    """, []
    yield "pointer_chain_unknown_slot", """f(i uint) uint uses mem:
 a=1
 p=&a
 pp=&p
 v=&*p
 pp[i][0]=9
 *v
    """, [("E130", 7, 3)]
    yield "pointer_value_index_load", """f() uint uses mem:
 a=1
 p=&a
 pp=&p
 v=&a
 r=pp[0]
 r[0]=9
 *v
""", [("E130", 8, 3)]
    yield "pointer_value_index_alias_load", """f() uint uses mem:
 a=1
 p=&a
 pp=&p
 v=&a
 r=pp[0]
 s=r
 s[0]=9
 *v
""", [("E130", 9, 3)]
    yield "pointer_value_index_rebind", """f() uint uses mem:
 a=1
 b=2
 p=&a
 q=&b
 pp=&p
 v=&a
 r=pp[0]
 pp[0]=&b
 r[0]=9
 *v
""", [("E130", 11, 3)]
    yield "pointer_value_dynamic_then_zero", """f(i uint) uint uses mem:
 a=1
 p=&a
 pp=&p
 ppp=&pp
 v=&*p
 x=ppp[i]
 y=x[0]
 y[0]=9
 *v
""", [("E130", 10, 3)]
    yield "pointer_value_dynamic_store", """f(i uint) uint uses mem:
 a=1
 p=&a
 pp=&p
 v=&a
 r=pp[i]
 r[0]=9
 *v
""", [("E130", 8, 3)]
    yield "pointer_value_conditional_parent", """f(c bool) uint uses mem:
 a=1
 b=2
 p=&a
 q=&b
 pp=&p
 if c: pp=&q
 v=&a
 r=pp[0]
 r[0]=9
 *v
""", [("E130", 11, 3)]
    yield "loaded_pointer_field_sibling", """struct Cell: n,spare uint
f() uint uses mem:
 a=Cell{1,2}
 p=&a
 pp=&p
 v=&a.n
 x=pp[0]
 x[0].spare=9
 *v
""", []
    yield "loaded_pointer_field_write", """struct Cell: n,spare uint
f() uint uses mem:
 a=Cell{1,2}
 p=&a
 pp=&p
 v=&a.spare
 x=pp[0]
 x[0].spare=9
 *v
""", [("E130", 9, 3)]
    yield "loaded_pointer_chain_write", """f() uint uses mem:
 a=1
 p=&a
 pp=&p
 ppp=&pp
 v=&a
 r=ppp[0][0]
 r[0]=9
 *v
""", [("E130", 9, 3)]
    yield "loaded_pointer_no_write", """f() uint uses mem:
 a=1
 p=&a
 pp=&p
 v=&a
 r=pp[0]
 x=r[0]
 *v
""", []
    yield "direct_address_index_write", """f() uint uses mem:
 a=1
 v=&a
 (&a)[0]=9
 *v
""", [("E130", 5, 3)]
    yield "direct_address_unknown_index_write", """f(i uint) uint uses mem:
 a=1
 v=&a
 (&a)[i]=9
 *v
""", [("E130", 5, 3)]
    yield "direct_address_pointer_slot_rebind", """f() uint uses mem:
 a=1
 b=2
 p=&a
 v=&a
 (&p)[0]=&b
 *v
""", []
    yield "direct_address_loaded_pointer_write", """f() uint uses mem:
 a=1
 p=&a
 v=&a
 r=(&p)[0]
 r[0]=9
 *v
""", [("E130", 7, 3)]
    yield "indexed_pair", """struct Pair: left,right uint
update(a,b *uint):
 *a=*a+1
 *b=*b+2
f(items []Pair):
 update(&items[0].left,&items[0].right)
""", []
    for kind, ty in (("slice", "[]Row"), ("array", "Row[2]")):
        header = """struct Cell: x,y uint
struct Row: left,right Cell
write(a,b *uint):
 *a=1
 *b=2
parent(c *Cell,u *uint):
 c.x=1
 *u=2
""" + f"f(items {ty}):\n"
        for label, call, overlap in (
            ("siblings", "write(&items[0].left.x,&items[0].left.y)", False),
            ("branches", "write(&items[1].left.x,&items[1].right.x)", False),
            ("same", "write(&items[0].left.x,&items[0].left.x)", True),
            ("prefix", "parent(&items[0].left,&items[0].left.y)", True),
            ("other", "parent(&items[0].left,&items[0].right.y)", False),
        ):
            yield f"indexed_{kind}_{label}", header + f" {call}\n", [("E132", 10, 2)] if overlap else []
    yield "direct_address_sibling_field_write", """struct Cell: n,spare uint
f() uint uses mem:
 a=Cell{1,2}
 v=&a.n
 (&a)[0].spare=9
 *v
""", []
    yield "direct_array_address_same_field_write", """struct Cell: n,spare uint
f() uint uses mem:
 a=[Cell{1,2}]
 v=&a[0].spare
 (&a[0])[0].spare=9
 *v
""", [("E130", 6, 3)]
    yield "slice_parameter_write", """f(s []uint) uint uses mem:
 v=&s[0]
 s[0]=9
 *v
""", [("E130", 4, 3)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    binaries, mode = parse_compilers(parser)
    (ROOT / "target").mkdir(exist_ok=True)
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_ptr_index_", dir=ROOT / "target") as folder:
        for name, source, expected in cases(selfhost_only=len(binaries) == 1):
            total += 1
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            results = [check(binary, path) for binary in binaries]
            first = results[0]
            if not matching_results(results) or first[0] != Counter(expected) or first[1]:
                print(f"FAIL {name}", [item[:2] for item in results], "expected", expected)
                continue
            passed += 1
    print(f"Pointer index writes passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
