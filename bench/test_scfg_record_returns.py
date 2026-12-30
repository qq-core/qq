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
