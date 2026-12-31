#!/usr/bin/env python3
"""Check field origins across calls that forward a tuple or a record."""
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
    # A repeated field still borrows its backing after a named call.
    for label, body, origin in (
        ("repeat", "p=Pair{y,x}\n (p.first,p.first)", "b"),
        ("saved", "p=Pair{y,x}\n v=p.second\n (v,v)", "a"),
        ("forward", "twice(b=x,a=y)", "b"),
    ):
        for i, bind in enumerate(("v,_", "_,v")):
            for owner in "ab":
                code = f"""import std/str
struct Pair: first,second str
twice(a,b str) (str,str):
 p=Pair{{a,b}}
 (p.first,p.first)
select(x,y str) (str,str):
 {body}
run(a,b *str.Buf) uint uses alloc:
 {bind}=select(y=b.as_str(),x=a.as_str())
 {owner}.push("more")
 v.len
"""
                yield f"{label}_{i}_{owner}", code, "E130" if owner == origin else None

    for name, body in (
        ("tuple", "saved=y\n p=swap(y=saved,x=x)\n p"),
        ("fields", "p=Views{right=y left=x}\n first=p.right\n pair(y=p.left,x=first)"),
    ):
        for binding, origin in (("v,_", "b"), ("_,v", "a")):
            for owner in "ab":
                code = f"""import std/str
struct Views: left,right str
pair<T>(x,y T) (T,T): (x,y)
swap(x,y str) (str,str): pair(y=x,x=y)
copy(x,y str) (str,str):
 {body}
run(a,b *str.Buf) uint uses alloc:
 {binding}=copy(y=b.as_str(),x=a.as_str())
 {owner}.push("more")
 v.len
"""
                yield f"{name}_{binding.index('v')}_{owner}", code, "E130" if owner == origin else None

    for mode, update, origins in (
        ("sibling", "r.pair.right=&c", "b"),
        ("branch", "if flag: r.pair.left=&c", "bc"),
        ("replace", "r.pair.left=&c", "c"),
    ):
        for owner in "abc":
            for prefix, body in (
                ("", " Outer{pair(y=x,x=y)}"),
                ("nested_", "\n box=Boxed{0,pair(y=x,x=y)}\n Outer{box.inner}"),
            ):
                code = f"""struct Pair: left,right *uint
struct Boxed: n uint,inner Pair
struct Outer: pair Pair
pair(x,y *uint) Pair: Pair{{left=x right=y}}
wrap(x,y *uint) Outer:{body}
run(flag bool) uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
 r=wrap(y=&b,x=&a)
 {update}
 apply Fn(const *uint) uint = |p| {{ *r.pair.left=4; *p }}
 apply(&{owner})
"""
                yield f"{prefix}{mode}_{owner}", code, "E132" if owner in origins else None

    # A whole local can carry seven fields before the result adds its own prefix.
    for form, depth, value in (("cast", 1, "x as *uint"), ("address", 1, "&*x"), ("deep", 7, "x")):
        types = "struct Level1: base *uint\n"
        for i in range(2, depth + 1):
            types += f"struct Level{i}: base Level{i-1}\n"
        for i in range(1, depth + 1):
            value = f"Level{i}{{{value}}}"
        for owner in "ab":
            code = types + f"""struct Result: left Level{depth},right *uint
build(x,y *uint) Result:
 tmp={value}
 Result{{tmp,y}}
run() uint:
 a=1 as uint
 b=2 as uint
 r=build(&a,&b)
 f Fn(const *uint) uint = |arg| {{ *r.left{'.base'*depth}=4; *arg }}
 f(&{owner})
"""
            yield f"mapped_{form}_{owner}", code, "E132" if owner == "a" else None


def main():
    tools, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    passed = 0
    with tempfile.TemporaryDirectory(prefix="scfg_return_chain_") as folder:
        for total, (name, code, error) in enumerate(cases(), 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(code, encoding="utf-8")
            expected = Counter([(error, len(code.splitlines()), 2)] if error else [])
            results = [check(tool, path) for tool in tools]
            if all(actual == expected and not other for actual, other, _ in results):
                passed += 1
            else:
                print("FAIL", name, results, "expected", expected)
    print(f"Forwarded return fields passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
