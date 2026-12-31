#!/usr/bin/env python3
"""Check guarded borrows among independent argument roots in Selfhost cutover."""
import argparse
from collections import Counter
from itertools import permutations
from pathlib import Path
import tempfile

if __package__:
    from .scfg_test_args import parse_compilers
    from .test_scfg_cutover_gate import check
else:
    from scfg_test_args import parse_compilers
    from test_scfg_cutover_gate import check


def cases():
    start = """send(a *int,other const *int,b const *int) int:
 *a=*b+*other
 *a
step(x []int,i,j uint) int:
 y int[2]=[5,6]
"""
    args = ("a=&x[i]", "b=&x[j]", "other=&y[0]")
    for index, order in enumerate(permutations(args)):
        line = f"return send({','.join(order)})"
        yield f"order_{index}", start + f" if i<j:\n  {line}\n 0\n", []
        overlap = line.replace("&y[0]", "&x[i]")
        yield f"same_{index}", start + f" if i<j:\n  {overlap}\n 0\n", [("E132", 7, 10)]
    for name, prefix, guard, extra, ok in (
        ("unknown", "", "i<=j", "&y[0]", False),
        ("other_param", "", "i!=j", "&z[0]", True),
        ("alias", " t=x[..]\n", "i<j", "&t[i]", False),
        ("saved", " t=&x[i]\n", "i<j", "t", False),
        ("written", "", "i<j", "&y[if i==0 { j=i; 0 } else { 1 }]", False),
    ):
        source = start.replace("x []int", "x,z []int") if name == "other_param" else start
        source += prefix + f" if {guard}:\n  return send(&x[i],{extra},&x[j])\n 0\n"
        yield name, source, [] if ok else [("E132", len(source.splitlines()) - 1, 10)]
    yield "trailing_count", """send(a *int,b const *int,n uint): *a=*b+n as int
step(x []int,i uint):
 send(&x[i],&x[i+1],3)
""", []
    scalar = """send(a *int,n int,b const *int): *a=*b+n
step(x []int,i,j uint,n int):
"""
    for name, guard, args, ok in (
        ("literal", "i<j", "&x[i],3,&x[j]", True),
        ("named", "i!=j", "b=&x[j],a=&x[i],n=n", True),
        ("weak", "i<=j", "&x[i],3,&x[j]", False),
        ("same", "i<j", "&x[i],3,&x[i]", False),
        ("offset", "i>0", "&x[i],n+1,&x[i+1]", True),
        ("read", "i<j", "&x[i],x[i],&x[j]", True),
        ("write", "i>0", "&x[i],if i>0 { i--; 3 } else: 0,&x[i+1]", False),
    ):
        code = scalar + f" if {guard}:\n  send({args})\n"
        yield "scalar_" + name, code, [] if ok else [("E132", 4, 3)]
    rebound = """send(a *int,other *int,b const *int) int:
 *a=100
 *other=200
 *a+*b
struct Box: p *[]int
Box.set(s []int): *p=s
step(x,y []int,i,j uint) int:
 b=Box{p=&y}
 b.set(x)
 if i<j:
  return send(&x[i],&y[0],&x[j])
 0
"""
    yield "rebound_extra", rebound, [("E132", 11, 10)]
    yield "rebound_pair", rebound.replace("p=&y", "p=&x").replace("b.set(x)", "b.set(y)"), [("E132", 11, 10)]
    slices = """mix(a []int,b const []int,p const *int):
 if a.len>0 && b.len>0: a[0]=b[0]+*p
run(x []int,i,j uint):
 y int[1]=[5]
"""
    for guard, ok in (("i<=j", True), ("i!=j", False)):
        yield "slices_" + str(ok), slices + f" if {guard}: mix(x[..i],x[j..],&y[0])\n", [] if ok else [("E132", 5, 11)]


def main():
    tools, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    misses = 0
    with tempfile.TemporaryDirectory(prefix="scfg_regions_") as folder:
        for total, (label, source, expected) in enumerate(cases(), 1):
            path = Path(folder) / (label + ".qq")
            path.write_text(source, encoding="utf-8")
            values = [check(tool, path)[:2] for tool in tools]
            if any(value != (Counter(expected), 0) for value in values):
                print("FAIL", label, values, "expected", expected)
                misses += 1
    print(f"Guarded regions passed {total - misses}/{total} {mode} cases")
    return int(misses != 0)


if __name__ == "__main__":
    raise SystemExit(main())
