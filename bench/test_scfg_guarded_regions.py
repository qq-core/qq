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

    pairs = """both(a []int,b const []int,c []int,d const []int):
 if a.len>0&&b.len>0: a[0]=b[0]
 if c.len>0&&d.len>0: c[0]=d[0]
step(x,y []int,i,j,k uint):
"""
    for name, args, ok in (
        ("first", "x[..k],x[k..],y[..i],y[j..]", True),
        ("last", "x[..i],x[j..],y[k..],y[..k]", True),
        ("named", "d=x[k..],b=y[j..],c=x[..k],a=y[..i]", True),
        ("two_guards", "x[..i],x[j..],y[..i],y[j..]", False),
        ("reversed", "x[..k],x[k..],y[..j],y[i..]", False),
        ("third", "x[..i],x[i..],x[j..],y[..k]", False),
        ("third_last", "x[..i],x[j..],x[i..],y[..k]", False),
    ):
        src = pairs + f" if i<=j:\n  both({args})\n"
        yield "boundary_" + name, src, [] if ok else [("E132", 6, 3)]
    stale = pairs + " if i<=j:\n  j=0\n  both(x[..k],x[k..],y[..i],y[j..])\n"
    yield "boundary_changed", stale, [("E132", 7, 3)]

    points = """copy(out *int,other const *int,left []int,right const []int):
 *out=*other
 if left.len>0&&right.len>0: left[0]=right[0]
step(rows,x []int,i,j,k uint):
 if i<j:
  copy(right=x[k..],other=&rows[j],out=&rows[i],left=x[..k])
"""
    yield "boundary_points", points, []
    yield "boundary_equal", points.replace("i<j", "i<=j"), [("E132", 6, 3)]

    cells = """struct Cell: value int
Cell.copy(other const *Cell,left []int,right const []int):
 value=other.value
 if left.len>0&&right.len>0: left[0]=right[0]
step(rows []Cell,x []int,i,j,k uint):
 if j>i:
  rows[i].copy(left=x[k..],other=&rows[j],right=x[..k])
"""
    yield "boundary_receiver", cells, []
    yield "boundary_overlap", cells.replace("x[k..]", "x[..k]"), [("E132", 7, 3)]

    fields = """struct Row: a int[6],short int[3]
struct Frame: left,right Row
"""
    record = fields + """send(a *int,b const *int): *a=*b
step(x *Frame,i,j uint):
"""
    for name, guard, j, ok in (
        ("named", "i<j", "j", True),
        ("weak", "i<=j", "j", False),
        ("same", "i<j", "i", False),
        ("shift", "i<j", "j - 1", False),
        ("neighbor", "i>0", "i+1", True),
    ):
        call = f"send(b=&x.left.a[{j}],a=&x.left.a[i])"
        yield "field_" + name, record + f" if {guard}:\n  {call}\n", [] if ok else [("E132", 6, 3)]
    point = "  send(&x.left.a[i],&x.left.a[j])\n"
    for name, prefix, tail, ok in (
        ("changed", " if i<j:\n  j=i\n", "", False),
        ("addressed", " p=&i\n _=*p\n if i<j:\n", "", False),
        ("last", " p=x.left.a[..]\n _=p.len\n if i<j:\n", "", True),
        ("live", " p=x.left.a[..]\n if i<j:\n", "  _=p[i]\n", False),
    ):
        source = record + prefix
        yield "field_" + name, source + point + tail, [] if ok else [("E132", source.count("\n") + 1, 3)]
    trio = fields + """send(a *int,b,c const *int): *a=*b+*c
step(i,j uint,x *Frame):
"""
    for name, init, other, ok in (
        ("local", "y=Frame{}", "&y.left.a[i]", True),
        ("sibling", "y=i", "&x.right.a[y]", True),
        ("pointer", "y=x", "&y.left.a[i]", False),
        ("view", "y=x.left.a[..]", "&y[i]", False),
    ):
        text = trio + f" {init}\n if i<j:\n  send(c=&x.left.a[j],b={other},a=&x.left.a[i])\n"
        yield "field_third_" + name, text, [] if ok else [("E132", 7, 3)]
    ranges = fields + """swap(a,b []int):
 if a.len!=0&&b.len!=0:
  a[0]=b[0]
  b[0]=1
step(i,j uint):
 x=Frame{}
"""
    for name, guard, ok in (("gap", "i>=j", True), ("touch", "i>j", True), ("weak", "i<j", False)):
        text = ranges + f" if {guard}: return\n swap(x.left.a[j..],x.left.a[..i])\n"
        yield "field_slice_" + name, text, [] if ok else [("E132", 10, 2)]

    for name, guard, ok in (
        ("pair", "if i<j&&j<x.left.a.len", True),
        ("weak", "if i<=j&&j<x.left.a.len", False),
        ("chain", "if i<j<x.left.a.len", True),
        ("different", "if i<j&&j<x.right.a.len", False),
    ):
        text = record + f" {guard}:\n" + point
        yield "field_length_" + name, text, [] if ok else [("E132", 6, 3)]
    for name, guard, ok in (
        ("distinct", "x.left.a[i]!=x.left.a[j]", True),
        ("branch", "i<j&&x.left.a[i]==x.left.a[j]", True),
        ("same", "x.left.a[i]==x.left.a[j]", False),
        ("either", "x.left.a[i]!=x.left.a[j]||i==j", False),
        ("sibling", "x.left.a[i]!=x.right.a[j]", False),
        ("other", "x.right.a[i]!=x.right.a[j]", False),
    ):
        text = record + f" if {guard}:\n" + point
        yield "field_value_" + name, text, [] if ok else [("E132", 6, 3)]
    indirect = record.replace("left,right Row", "left *Row")
    yield "field_indirect", indirect + " if i<j:\n" + point, [("E132", 6, 3)]
    extra = fields + scalar.replace("x []int", "x *Frame")
    step = " if i>0:\n  send(&x.left.a[i],if i>0 { i--; 3 } else: 0,&x.left.a[i+1])\n"
    yield "field_scalar_write", extra + step, [("E132", 6, 3)]
    loop = " for i in 1..x.left.a.len: send(&x.left.a[0],&x.left.a[i])\n"
    yield "field_length_loop", record + loop, []
    for name, guard, ok in (("touch", "i>j", True), ("overlap", "i<j", False)):
        text = ranges + f" if {guard}: return\n swap(x.left.a[j..x.left.a.len],x.left.a[..i])\n"
        yield "field_limit_" + name, text, [] if ok else [("E132", 10, 2)]
    for op, ok in (("==", True), ("!=", False)):
        text = ranges + f" if i{op}x.left.a.len:\n  swap(x.left.a[i..x.left.a.len],x.left.a[..j])\n"
        yield "field_empty_" + str(ok), text, [] if ok else [("E132", 10, 3)]
        local = ranges.replace("x=Frame{}", "x int[6]")
        text = local + f" if i{op}x.len:\n  swap(x[i..x.len],x[..j])\n"
        yield "local_empty_" + str(ok), text, [] if ok else [("E132", 10, 3)]
    for name, guard, span, ok in (
        ("same", "a", "x.left.a.len..", True),
        ("guard", "short", "i..x.left.a.len", False),
        ("bound", "a", "x.left.short.len..", False),
    ):
        text = ranges + f" if i==x.left.{guard}.len:\n  swap(x.left.a[{span}],x.left.a[..j])\n"
        yield "unequal_" + name, text, [] if ok else [("E132", 10, 3)]
    boundary = fields + """mix(a *int,b []int): *a=b[0]
step(x *Frame,i uint):
 if i<x.left.a.len:
"""
    for span, ok in (("..i", True), ("i..x.left.a.len", False)):
        text = boundary + f"  mix(&x.left.a[i],x.left.a[{span}])\n"
        yield "field_prefix_" + str(ok), text, [] if ok else [("E132", 6, 3)]
    choose = """choose(a *uint,x *Frame) *Frame:
 *a=0
 x
"""
    text = record + " if i<j&&j<choose(&j,x).left.a.len:\n" + point
    yield "field_length_call", text + choose, [("E132", 6, 3)]
    text = ranges + " if i<=j:\n  swap(x.left.a[j..choose(&i,&x).left.a.len],x.left.a[..i])\n"
    yield "field_limit_call", text + choose, [("E132", 10, 3)]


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
