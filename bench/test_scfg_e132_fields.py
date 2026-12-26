#!/usr/bin/env python3
"""Check SCFG call arguments with projected fields and shared backing."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .test_scfg_cutover_gate import ROOT, check
else:
    from test_scfg_cutover_gate import ROOT, check


def cases():
    yield from indexed()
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
    wide = ",".join(f"f{i}" for i in range(88))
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
    levels = "".join(f"struct P{i+1}: inner P{i}\n" for i in range(8))
    deep = "struct P0: a,b uint\n" + levels + """write(a,b *uint): *a=*b
parent(r *P0,b *uint): r.a=*b
f(p *P8):
"""
    path = "p." + "inner." * 8
    yield "deep_disjoint", deep + f" write(&{path}a,&{path}b)\n", False
    yield "deep_same", deep + f" write(&{path}a,&{path}a)\n", True
    yield "deep_parent", deep + f" parent(&{path[:-1]},&{path}a)\n", True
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
    with tempfile.TemporaryDirectory(prefix="scfg_e132_", dir=ROOT / "target") as folder:
        for name, source, conflict in cases():
            total += 1
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            first, second = (check(binary, path) for binary in binaries)
            expected = Counter([("E132", len(source.splitlines()), 2)] if conflict else [])
            if first != second or first[1] or first[0] != expected:
                print("FAIL", name, first[:2], second[:2], "expected", expected)
                continue
            passed += 1
    print(f"Call field paths passed {passed}/{total} paired cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
