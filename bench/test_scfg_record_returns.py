#!/usr/bin/env python3
"""Check which input backs a returned field after copying or replacing its siblings."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .scfg_test_args import parse_compilers
    from .test_scfg_cutover_gate import check
else:
    from scfg_test_args import parse_compilers
    from test_scfg_cutover_gate import check


def cases():
    for name, body, sources in (
        ("locals", "u=y\n v=x\n return (u,v)", "ba"),
        ("copy", "pair=(x,y)\n saved=pair\n saved", "ab"),
    ):
        for index, unpack in enumerate(("v,_", "_,v")):
            for owner in "ab":
                code = f"""import std/str
make(x,y str) (str,str):
 {body}
run(a,b *str.Buf) uint uses alloc:
 {unpack}=make(y=b.as_str(),x=a.as_str())
 {owner}.push("more")
 v.len
"""
                expected = [("E130", len(code.splitlines()), 2)] if owner == sources[index] else []
                yield f"{name}_{index}_{owner}", code, expected

    for name, body, field, setup, sources in (
        ("partial", "v=Pair{x,y}\n v", "", "r.right=&c", "a"),
        ("conditional", "v=Pair{x,y}\n v", "", "if flag: r.left=&c", "ac"),
        ("overwrite", "v=Pair{x,y}\n v", "", "r.left=&c", "c"),
        ("copy", "v Pair=Pair{right=x left=y}\n copy=v\n copy", "", "r.right=&c", "b"),
        ("nested", "v=Pair{y,x}\n outer=Outer{v}\n outer", ".pair", "r.pair.right=&c", "b"),
        ("literal", "Outer{Pair{x,y}}", ".pair", "r.pair.right=&c", "a"),
    ):
        for owner in "abc":
            result = "Outer" if field else "Pair"
            code = f"""struct Pair: left,right *uint
struct Outer: pair Pair
make(x,y *uint) {result}:
 {body}
run(flag bool) uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
 r=make(y=&b,x=&a)
 {setup}
 apply Fn(const *uint) uint = |p| {{ *r{field}.left=4; *p }}
 apply(&{owner})
"""
            expected = [("E132", len(code.splitlines()), 2)] if owner in sources else []
            yield f"{name}_{owner}", code, expected

    yield from constructor_cases()


def constructor_cases():
    packet = """enum Packet<T>: Empty, Frame(tag uint,label T,count uint), Slice(data const []byte,count uint)
"""
    source = packet + "struct Source: bytes byte[2]\n"
    for name, ty, expr in (
        ("position", "str", "Packet.Frame(0,s.bytes,1)"),
        ("named", "str", "Packet.Frame(label=s.bytes,count=2,tag=0)"),
        ("explicit", "str", "(Packet<str>.Frame(count=3,tag=0,label=s.bytes))"),
        ("slice", "str", "Packet.Slice(count=4,data=s.bytes)"),
        ("view", "str", "Packet.Slice(data=s.bytes[..],count=5)"),
        ("array", "byte[2]", "Packet.Frame(label=s.bytes,count=6,tag=0)"),
    ):
        result = f"Packet<{ty}>"
        local = source + f"build() {result}:\n s=Source{{}}\n {expr}\n"
        yield "local_" + name, local, [("E122", 3, 1)] if ty == "str" else []
        yield "caller_" + name, source + f"build(s const *Source) {result}: {expr}\n", []
        write = source + f"""build(s *Source):
 p {result} = {expr}
 s.bytes=[3 as byte,4 as byte]
 _=p
"""
        yield "write_" + name, write, [("E130", 6, 4)] if ty == "str" else []

    wrap = source + "wrap(s const *Source) Packet<str>: Packet.Frame(label=s.bytes,count=7,tag=0)\n"
    yield "wrap_local", wrap + "build() Packet<str>:\n s=Source{}\n wrap(&s)\n", [("E122", 4, 1)]
    yield "wrap_caller", wrap + "build(s const *Source) Packet<str>: wrap(s)\n", []

    # Packing a view does not extend or end the statement that owns it.
    temp = """import std/str
enum V: S(str)
size(v V) uint: match v { V.S(s): s.len }
run() uint uses alloc:
"""
    value = 'V.S(str.buf_from("ok"))'
    yield "consume", temp + f" size({value})\n", []
    yield "retain", temp + f" v={value}\n size(v)\n", [("E122", 5, 4)]
    yield "select", temp + f" match {value} {{ V.S(s): s.len }}\n", []

    owner = packet + "struct Owner: n uint\nOwner.close(): _=n\n"
    for name, expr in (
        ("position", "Packet.Frame(0,x,1)"),
        ("named", "Packet.Frame(label=x,count=2,tag=0)"),
        ("explicit", "(Packet<Owner>.Frame(count=3,tag=0,label=x))"),
    ):
        start = owner + f"build(x Owner) Packet<Owner>:\n p={expr}\n"
        yield "take_" + name, start + " p\n", []
        yield "read_" + name, start + " _=x.n\n p\n", [("E123", 6, 4)]
        yield "reset_" + name, start + " x=Owner{}\n _=x.n\n p\n", []


def main():
    tools, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_record_returns_") as folder:
        for total, (name, code, expected) in enumerate(cases(), 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(code, encoding="utf-8")
            results = [check(tool, path) for tool in tools]
            if all(actual == Counter(expected) and not other for actual, other, _ in results):
                passed += 1
            else:
                print("FAIL", name, results, "expected", expected)
    print(f"Record return fields passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
