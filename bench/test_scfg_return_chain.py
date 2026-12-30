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
    for binding, origin in (("v,_", "b"), ("_,v", "a")):
        for owner in "ab":
            code = f"""import std/str
pair<T>(x,y T) (T,T): (x,y)
swap(x,y str) (str,str): pair(y=x,x=y)
copy(x,y str) (str,str):
 saved=y
 p=swap(y=saved,x=x)
 p
run(a,b *str.Buf) uint uses alloc:
 {binding}=copy(y=b.as_str(),x=a.as_str())
 {owner}.push("more")
 v.len
"""
            yield f"tuple_{binding.index('v')}_{owner}", code, "E130" if owner == origin else None

    for mode, update, origins in (
        ("sibling", "r.pair.right=&c", "b"),
        ("branch", "if flag: r.pair.left=&c", "bc"),
        ("replace", "r.pair.left=&c", "c"),
    ):
        for owner in "abc":
            code = f"""struct Pair: left,right *uint
struct Outer: pair Pair
pair(x,y *uint) Pair: Pair{{left=x right=y}}
wrap(x,y *uint) Outer: Outer{{pair(y=x,x=y)}}
run(flag bool) uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
 r=wrap(y=&b,x=&a)
 {update}
 apply Fn(const *uint) uint = |p| {{ *r.pair.left=4; *p }}
 apply(&{owner})
"""
            yield f"{mode}_{owner}", code, "E132" if owner in origins else None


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
