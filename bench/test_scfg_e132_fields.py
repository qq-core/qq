#!/usr/bin/env python3
"""Check SCFG call arguments with projected fields and shared backing."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .test_scfg_e132_calls import byte_windows, selectors, lookup_reads, reservations, receiver_retention
    from .test_scfg_e132_projections import scalar_reads
    from .test_scfg_e132_evaluation_order import nested_writes, output_order
    from .test_scfg_cutover_gate import ROOT, check
else:
    from test_scfg_e132_calls import byte_windows, selectors, lookup_reads, reservations, receiver_retention
    from test_scfg_e132_projections import scalar_reads
    from test_scfg_e132_evaluation_order import nested_writes, output_order
    from test_scfg_cutover_gate import ROOT, check


def cases():
    yield from indexed()
    yield from copied_reads()
    yield from nested_writes()
    yield from output_order()
    yield from reservations()
    yield from receiver_views()
    yield from receiver_retention()
    yield from byte_windows()
    yield from scalar_reads()
    yield from selectors()
    yield from lookup_reads()
    pad = ",".join(f"f{i}" for i in range(31))
    decl = f"""struct Row: {pad},x,y uint
write(a,b *uint): *a=*b
parent(r *Row,b *uint): r.x=*b
"""
    for kind, ty in (("value", "Row"), ("pointer", "*Row")):
        for name, args, conflict in (
            ("wide", "write(&r.x,&r.y)", False),
            ("boundary", "write(&r.f30,&r.x)", False),
            ("same", "write(&r.x,&r.x)", True),
            ("ancestor", "parent(&r,&r.x)" if ty == "Row" else "parent(r,&r.x)", True),
        ):
            yield f"{kind}_{name}", decl + f"f(r {ty}):\n {args}\n", conflict
    nested = decl + "struct Pair: a,b Row\nf(p Pair):\n"
    yield "nested_siblings", nested + " write(&p.a.x,&p.b.x)\n", False
    yield "nested_parent", nested + " parent(&p.a,&p.a.x)\n", True
    yield "other_parent", nested + " parent(&p.a,&p.b.x)\n", False
    yield "saved_slot", decl + "f(r Row):\n p=&r.x\n write(p,&r.x)\n", True
    table = """import std/vec
struct Row: n uint,label str
struct Ctx: rows vec.Vec<Row>
grow(c *Ctx,i uint) uint uses alloc:
 c.rows.push(Row{i,""})
 i+1
write(p *uint) uint { *p=1; 1 }
replace(r *Row) uint { r.n=2; 2 }
Row.ptr() *Row: self
f(c *Ctx) uses alloc:
"""
    for name, setup, assignment, conflict in (
        ("local", "r=c.rows[0]", "r.n=grow(c,r.n)", False),
        ("copy", "x=c.rows[0]\n r=x", "r.n=grow(c,x.n)", False),
        ("pointer", "r=&c.rows[0]", "r.n=grow(c,r.n)", True),
        ("indexed", "x=3", "c.rows[0].n=grow(c,x)", True),
        ("direct", "r=c.rows[0]", "r.n=write(&r.n)", True),
        ("parent", "r=c.rows[0]", "r.n=replace(&r)", True),
        ("saved", "r=c.rows[0]\n p=&r.n", "r.n=write(p)", True),
        ("method", "r=c.rows[0]\n a=r.ptr()", "r.n=replace(a)", True),
    ):
        yield "slot_" + name, table + f" {setup}\n {assignment}\n", conflict
    wide = ",".join(f"f{i}" for i in range(88))
    row = f"""struct Row: {wide} uint, x,y uint
write(a,b *uint): *a=*b
parent(r *Row,b *uint): r.x=*b
"""
    for kind, header, base in (("self", "Row.probe()", "self"), ("use", "probe(use p *Row)", "p")):
        for name, call, conflict in (
            ("explicit", f"write(&{base}.x,&{base}.y)", False),
            ("unqualified", "write(&x,&y)", False),
            ("mixed", f"write(&{base}.x,&y)", False),
            ("same", f"write(&x,&{base}.x)", True),
            ("parent", f"parent({base},&x)", True),
        ):
            yield f"{kind}_{name}", row + f"{header}:\n {call}\n", conflict
        yield f"{kind}_indirect", f"""struct Entry: n uint
struct Row: {wide} uint, x,y *Entry
write(a,b *uint): *a=*b
{header}:
 write(&x.n,&y.n)
""", True
    vectors = f"""import std/vec
struct Output: left,right vec.Vec<uint>
struct Work: {wide} uint, dirs,libs vec.Vec<str>, marks vec.Vec<bool>, out Output
link(a,b *vec.Vec<str>) uses alloc {{ a.push("x"); b.push("y") }}
mark(a *vec.Vec<bool>,b *Output) uses alloc {{ a.push(true); b.left.push(1) }}
f(w *Work) uses alloc:
"""
    yield "vector_pair", vectors + " link(&w.dirs,&w.libs)\n", False
    yield "vector_same", vectors + " link(&w.libs,&w.libs)\n", True
    yield "owned_record", vectors + " mark(&w.marks,&w.out)\n", False
    yield "pointer_slots", f"""struct Wide: {wide} uint, a,b *uint
write(a,b **uint): *(*a)=*(*b)
f(w *Wide):
 write(&w.a,&w.b)
""", True
    yield "through_pointer", f"""struct Entry: value uint
struct Wide: {wide} uint, a,b *Entry
write(a,b *uint): *a=*b
f(w *Wide):
 write(&w.a.value,&w.b.value)
""", True
    members = """struct Entry: x,y uint
struct Other: x uint
struct Pair: a,b *Entry, c *Other
write(a,b *uint): *a=*b
f(p *Pair):
"""
    for name, arg, error in (("same_target", "b.x", True), ("sibling", "b.y", False), ("other", "c.x", False)):
        yield name, members + f" write(&p.a.x,&p.{arg})\n", error
    for size in (1, 88):
        pad = ",".join(f"f{i}" for i in range(size))
        yield f"pointer_elements_{size}", f"""import std/vec
struct Wide: {pad} uint, a,b vec.Vec<*uint>
write(a,b *vec.Vec<*uint>): *(*a)[0]=*(*b)[0]
f(w *Wide):
 write(&w.a,&w.b)
""", True
    yield "pointed_parent", f"""struct Entry: n uint
struct Owner: part Entry
struct Pair: {wide} uint, a *Owner,b *Entry
write(a *Entry,b *uint): a.n=*b
f(p *Pair):
 write(&p.a.part,&p.b.n)
""", True
    yield "inline_member", f"""struct Entry: n uint
struct Pair: {wide} uint, a Entry,b *Entry
write(a,b *uint): *a=*b
f(p *Pair):
 write(&p.a.n,&p.b.n)
""", True
    for ty, read in (("const *uint", "*b.p"), ("const []uint", "b.p[0]")):
        yield "const_member_" + ("ptr" if "*" in ty else "slice"), f"""struct Ref: p {ty}
struct Wide: {wide} uint, x uint,r Ref
write(a *uint,b const *Ref): *a={read}
f(w *Wide):
 write(&w.x,&w.r)
""", True
    yield "shared_slice", f"""struct Wide: {wide} uint, a []uint,b []uint
write(a,b *uint): *a=*b
f(w *Wide):
 write(&w.a[0],&w.b[0])
""", True
    yield "slice_args", f"""struct Wide: {wide} uint, a []uint,b []uint
write(a []uint,b []uint): a[0]=b[0]
f(w *Wide):
 write(w.a,w.b)
""", True
    yield "string_bytes", f"""import std/str
struct Wide: {wide} uint, out str.Buf, note str
append(a *str.Buf,b str) uses alloc: a.push(b)
f(w *Wide) uses alloc:
 append(&w.out,w.note)
""", True
    yield "vector_pointers", f"""import std/vec
struct Wide: {wide} uint, a,b *vec.Vec<uint>
write(a,b **vec.Vec<uint>) uses alloc: (*a).push((*b)[0])
f(w *Wide) uses alloc:
 write(&w.a,&w.b)
""", True
    for n in (8, 20):
        levels = "".join(f"struct P{i+1}: inner P{i},side uint\n" for i in range(n))
        deep = "struct P0: a,b uint\n" + levels + """write(a,b *uint): *a=*b
parent(r *P0,b *uint): r.a=*b
""" + f"f(p *P{n}):\n"
        path = "p." + "inner." * n
        yield f"deep_{n}_disjoint", deep + f" write(&{path}a,&{path}b)\n", False
        yield f"deep_{n}_side", deep + f" write(&{path}b,&p.side)\n", False
        yield f"deep_{n}_same", deep + f" write(&{path}a,&{path}a)\n", True
        yield f"deep_{n}_parent", deep + f" parent(&{path[:-1]},&{path}a)\n", True
    yield "loaded_pointers", """struct Pair: a,b *uint
write(a,b *uint): *a=*b
f():
 v=1
 w=2
 p=Pair{&v,&w}
 p.b=&v
 write(p.a,p.b)
""", True

    for size in (1, 88):
        pad = ",".join(f"f{i}" for i in range(size))
        decl = f"""struct Entry: x uint, a uint[2]
struct Pair: {pad} uint, a,b *Entry
write(a,b *uint): *a=*b
f(p *Pair):
"""
        yield f"pointed_array_{size}", decl + " write(&p.a.a[0],&p.b.a[0])\n", True
        yield f"explicit_deref_{size}", decl + " write(&(*p.a).x,&(*p.b).x)\n", True
        yield f"mixed_data_{size}", f"""import std/str
struct Entry: out str.Buf, note str
struct Pair: {pad} uint, a,b Entry
write(a,b *Entry) uses alloc: a.out.push(b.note)
f(p *Pair) uses alloc:
 write(&p.a,&p.b)
""", True
    local = """struct Pair: a []uint,b []uint
write(a,b []uint): a[0]=b[0]
f():
 a=[1,2]
 b=[3,4]
 p=Pair{a[..],b[..]}
"""
    yield "fresh_slices", local + " write(p.a,p.b)\n", False
    yield "loaded_slices", local + " x=p.a\n y=p.b\n write(x,y)\n", False
    yield "rebound_slices", local + " p.b=a[..]\n write(p.a,p.b)\n", True


def indexed():
    decl = """import std/vec
struct Options: files,dirs,libs vec.Vec<str>
record(s str,a,b *vec.Vec<str>) uses alloc { a.push(s); b.push("b") }
touch(s str,a *Options) uses alloc: a.files.push(s)
"""
    for kind, ty, pre in (("inline", "Options", "&"), ("pointer", "*Options", "")):
        for name, call, error in (
            ("index", "record(o.files[0],&o.dirs,&o.libs)", False),
            ("source", "record(o.dirs[0],&o.dirs,&o.libs)", True),
            ("whole", f"touch(o.files[0],{pre}o)", True),
            ("sibling", "record(o.files[0],&o.libs,&o.libs)", True),
        ):
            yield f"{kind}_{name}", decl + f"f(o {ty}) uses alloc:\n {call}\n", error
    wide = ",".join(f"x{i}" for i in range(40))
    extra = decl.replace("Options: files", f"Options: {wide} uint,files")
    yield "wide_index", extra + """f(o *Options) uses alloc:
 record(o.files[0],&o.dirs,&o.libs)
""", False
    yield "whole_address", decl + """f(o *Options) uses alloc:
 saved=&o
 record(o.files[0],&o.dirs,&o.libs)
""", True
    yield "stored_index", """import std/vec
import std/str
struct Data: files vec.Vec<str>, out str.Buf
write(s str,b *str.Buf) uses alloc: b.push(s)
f(o *Data) uses alloc:
 o.files.push(o.out.as_str())
 write(o.files[0],&o.out)
""", True
    data = """import std/vec
import std/str
struct Data: files vec.Vec<str>, out str.Buf
write(s str,b *str.Buf) uses alloc: b.push(s)
f(o *Data) uses alloc:
"""
    for name, body in (
        ("direct_buffer", "write(o.files[0],&o.out)"),
        ("saved_buffer", "saved=&o.out\n write(o.files[0],saved)"),
        ("receiver_buffer", "o.out.push(o.files[0])"),
    ):
        yield name, data + f" {body}\n", True


def receiver_views():
    for name, field, result, body, diagnostic in (
        ("copied", "n byte", "", "dst[0]=n", False),
        ("loaded", "n *byte", "", "dst[0]=*n", True),
        ("returned", "n byte", " bytes", "dst", True),
    ):
        yield "indexed_receiver_" + name, f"""import std/vec
struct Cell: {field}
Cell.take(dst bytes){result}: {body}
struct Page: cells Vec<Cell>,data Vec<byte>
Page.run(){result}:
 (&cells[0]).take(dst=data[..])
""", diagnostic

    inline = """struct Pair: left,right uint[2], n uint
Pair.take(data const []uint): left[0]=data[0]
"""
    for label, call in (("implicit", "take"), ("explicit", "self.take")):
        for field, error in (("right", False), ("left", True)):
            yield f"{label}_{field}", inline + f"Pair.copy():\n {call}({field}[..])\n", error
    for label, body, error in (
        ("sibling", "self.left[0]=data[0]", False),
        ("count", "n+=data[0]", False),
        ("both", "left[0]=data[0]\n right[1]=data[0]", True),
        ("deferred", "left[0]=data[0]\n defer { right[1]=1 }", True),
        ("whole", "*self=Pair{[1,2],[3,4],data[0]}", True),
    ):
        source = inline.replace("left[0]=data[0]", "\n " + body)
        yield "receiver_" + label, source + "f(p *Pair):\n p.take(p.right[1..])\n", error
    yield "receiver_local", inline + "f():\n p=Pair{[1,2],[3,4],0}\n p.take(p.right[..])\n", False
    yield "receiver_mutable_slice", inline.replace("const []", "[]") + "Pair.copy():\n take(right[..])\n", True
    bump = "bump(p *Pair) uint { p.right[0]++; 0 }\n"
    bound = "f(p *Pair):\n p.take(p.right[bump(p)..])\n"
    yield "receiver_bound", inline + bump + bound, (9, ("E130", 2))
    yield "receiver_indirect_store", """struct Ref: n uint
Ref.pick(p *uint) *uint: p
struct Pair: left Ref,right uint[2]
Pair.take(data const []uint): *left.pick(&right[0])=data[0]
Pair.copy():
 take(right[..])
""", True
    shared = "struct Pair: left []uint,right []uint\n"
    backing = shared + "Pair.take(data const []uint): left[0]=data[0]\nPair.copy():\n take(right[..])\n"
    yield "receiver_shared_backing", backing, True

    pair = "struct Pair: a,b uint[2]\n"
    for order, formals, args, named in (
        ("first", "p *Pair,data const []uint", "p,p.{}[..]", "data=p.{}[..],p=p"),
        ("last", "data const []uint,p *Pair", "p.{}[..],p", "p=p,data=p.{}[..]"),
    ):
        base = pair + f"take({formals}): p.a[0]=data[0]\nf(p *Pair):\n"
        for field in ("a", "b"):
            for kind, actual in (("pos", args), ("named", named)):
                call = f" take({actual.format(field)})\n"
                yield f"array_{order}_{field}_{kind}", base + call, field == "a"
        scalar = base.replace("a,b uint[2]", "a,b uint[2],n uint").replace("p.a[0]=", "p.n+=")
        yield f"array_{order}_scalar", scalar + f" take({args.format('b')})\n", False
    param = pair + "take(p *Pair,data const []uint):\n "
    for name, body in (
        ("other_store", "p.a[0]=data[0]\n p.b[1]++"),
        ("rebind", "*p=Pair{[3,4],[5,6]}"),
        ("defer", "p.a[0]=data[0]\n defer { p.b[0]++ }"),
        ("indirect", "q=&p.b[0]\n *q=data[0]"),
    ):
        yield "array_" + name, param + body + "\nf(p *Pair):\n take(p,p.b[..])\n", True
    source = "take(p *Pair,data const []uint): p.left[0]=data[0]\nf(p *Pair):\n take(p,p.right[..])\n"
    yield "array_shared", shared + source, True
    reversed_call = "take(data const []uint,p *Pair): p.left[0]=data[0]\nf(p *Pair):\n take(p.right[bump(p)..],p)\n"
    yield "array_bound", inline.splitlines(True)[0] + bump + reversed_call, (7, ("E130", 2))

    for ty, view, expr in (("byte", "str", "src[..] as str"), ("uint", "const []uint", "src[..]")):
        decl = f"""struct Source: data {view}
Source.copy(dst []{ty}): dst[0]=data[0]
f():
 src {ty}[2]=[1,2]
 dst {ty}[2]=[3,4]
"""
        init = f" r=Source{{{expr}}}\n"
        yield f"{ty}_reader_backing", decl + init + " r.copy(src[..])\n", True
        yield f"{ty}_reader_distinct", decl + init + " r.copy(dst[..])\n", False
        yield f"{ty}_reader_rebound", decl + init + f" r.data={expr.replace('src', 'dst')}\n r.copy(dst[..])\n", True

    # Copying a descriptor as bytes keeps the borrowed source reachable.
    decl = """struct Reader: data str, pos uint
Reader.pack(dst bytes):
 s=data
 trust { memcpy(dst.ptr,&s as const *byte,str.size) }
unpack(dst bytes) str: trust { *(dst.ptr as *str) }
Reader.consume(dst bytes):
"""
    for name, load in (("direct", "trust { *(dst.ptr as *str) }"), ("helper", "unpack(dst)")):
        yield f"descriptor_{name}", decl + f""" s={load}
 pos+=s.len
 dst[0]=0
f():
 r=Reader{{"abc",0}}
 dst byte[16]
 r.pack(dst[..])
 r.consume(dst[..])
""", True


def copied_reads():
    decl = """struct Row: name str, value uint
see(r *Row,n str) uint: r.value+n.len
change(r *Row,n str): r.name=n
relay(r *Row,n str): change(r,n)
observe(r *Row,n *str) uint: r.value+(*n).len
both(r,s *Row) uint: r.value+s.value
same(a,b *str) uint: (*a).len+(*b).len
"""
    for name, call, error in (
        ("read", "see(r,r.name)", False),
        ("read_temp", "name=r.name\n see(r,name)", False),
        ("read_named", "see(n=r.name,r=r)", False),
        ("read_local", "p=r\n see(p,p.name)", False),
        ("read_local_value", "s=Row{}\n p=&s\n see(p,p.name)", False),
        ("write_local", "p=r\n change(p,p.name)", True),
        ("parent_local", "p=r\n observe(p,&p.name)", True),
        ("same_local", "p=r\n both(p,p)", True),
        ("write", "change(r,r.name)", True),
        ("relay", "relay(r,r.name)", True),
        ("identical", "both(r,r)", True),
        ("parent", "observe(r,&r.name)", True),
        ("same", "same(&r.name,&r.name)", True),
        ("indirect", "op=see\n op(r,r.name)", True),
    ):
        yield name, decl + f"f(r *Row):\n {call}\n", error
    yield "declared_mem", """struct Row: name str, value uint
_see(r *Row,n str) uint uses mem: r.value+n.len
f(r *Row) uses mem:
 _see(r,r.name)
""", True
    for name, body, error in (
        ("field_value", "r.num+x.name.len", False),
        ("copy_write", "r.num=x.name.len\n r.num", True),
        ("retain_input", "r.tag=x.name\n r.num", True),
    ):
        yield name, """import std/vec
struct Item: name str
struct Table: xs vec.Vec<Item>, tag str,num uint
inspect(r *Table,x Item) uint:
 """ + body + """
f(r *Table):
 x=r.xs[0]
 inspect(r,x)
""", error

    yield "deferred", """struct Row: name str, value uint
change(r *Row,n str): r.name=n
later(r *Row,n str) uint:
 defer change(r,n)
 n.len
f(r *Row):
 later(r,r.name)
""", True
    yield "iter_relay", """struct Row: name str, value uint
Row.bump(n uint): value+=n
change(r *Row,n str) uint:
 for p in [r]: p.bump(n.len)
 r.value
relay(r *Row,n str) uint: change(r,n)
f(r *Row):
 relay(r,r.name)
""", True
    yield "reader_loop", """struct Row: names str[2]
lookup(r *Row,n str) bool:
 for i..2:
  if r.names[i]==n: return true
 false
indirect_read(r *Row,n str) bool: lookup(r,n)
f(r *Row):
 indirect_read(r,r.names[1])
""", False
    yield "shared_receiver", """struct Row: name str, value uint
Row.other(p *Row) uint: p.value+value
f(r Row):
 p=&r
 r.other(p)
""", True

    yield "reader_cleanup", """struct Row: name str, value uint
struct Guard: p *Row
Guard.close(): p.value++
see(r *Row,n str,g Guard) uint: r.value+n.len
f(r *Row,g Guard):
 see(r,r.name,g)
""", True

    nested = """struct Row: names str[2]
replace(r *Row): r.names[0]="b"
idx(r *Row) uint { defer replace(r); 0 }
see(r *Row,n str) uint: n.len
more(r *Row,n str,i uint) uint: n.len+i
f(r *Row):
"""
    yield "argument_index", nested + " see(r,r.names[idx(r)])\n", True
    yield "sibling_argument", nested + " more(r,r.names[0],idx(r))\n", True

    yield "caller_rebind", """struct Row: name str
see(i bool,r *Row,n str) uint: n.len
f(r,q *Row,b bool):
 see(0<(if b { r=q; 1 } else: 2)<3,r,r.name)
""", True


def main():
    if __package__:
        from .test_scfg_e132_byte_sink import byte_sinks, expected_sites
    else:
        from test_scfg_e132_byte_sink import byte_sinks, expected_sites
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, help="also require parity with this Stage 0 compiler")
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    binaries = tuple(path.resolve() for path in (args.stage0, args.selfhost) if path is not None)
    if len(binaries) == 2 and binaries[0].samefile(binaries[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_e132_", dir=ROOT / "target") as folder:
        passed = total = byte_sinks(binaries, Path(folder) / "sdk_cases")
        for total, (name, source, conflict) in enumerate(cases(), total + 1):
            path = Path(folder) / f"{name}.qq"
            with path.open("x") as fixture:
                fixture.write(source)
            reports = [check(binary, path) for binary in binaries]
            expected = Counter(expected_sites(source, conflict))
            if reports[0][:2] != (expected, 0) or any(report != reports[0] for report in reports[1:]):
                print("FAIL", name, *(report[:2] for report in reports), "expected", expected)
                continue
            passed += 1
    print(f"Call field paths passed {passed}/{total} {'paired' if args.stage0 else 'Selfhost'} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
