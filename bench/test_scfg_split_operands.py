#!/usr/bin/env python3
"""Check split slices beside computed scalar arguments."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .scfg_test_args import matching_results, parse_compilers
    from .test_scfg_cutover_gate import ROOT, check
else:
    from scfg_test_args import matching_results, parse_compilers
    from test_scfg_cutover_gate import ROOT, check


def receiver_cases():
    row = """struct Row: n int
Row.add(other *Row):
 n+=other.n
 other.n+=1
Row.read(other const *Row):
 n+=other.n
Row.fill(other []Row):
 n+=other[0].n
 other[0].n+=1
"""
    for label, guard, reject in (
        ("unknown", "", True),
        ("equal", " if i!=j: return\n", True),
        ("distinct", " if i==j: return\n", False),
        ("changed", " if i==j: return\n j=i\n", True),
    ):
        args = "apply(rows []Row,i,j uint):\n" + guard
        yield "receiver_" + label, row + args + " rows[i].add(&rows[j])\n", reject
    setup = row + "apply():\n rows Row[4]\n"
    for label, call, reject in (
        ("read", "rows[0].read(&rows[0])", True),
        ("separate", "rows[0].read(&rows[1])", False),
        ("inside", "rows[1].fill(rows[..2])", True),
        ("outside", "rows[2].fill(rows[..2])", False),
        ("saved", "p.add(&rows[0])", True),
        ("next", "p.add(&rows[1])", False),
        ("backing", "part[0].add(&rows[0])", True),
    ):
        init = ""
        if label in ("saved", "next"):
            init = " p=&rows[0]\n"
        elif label == "backing":
            init = " part=rows[..]\n"
        yield "receiver_" + label, setup + init + " " + call + "\n", reject


def cases():
    yield from receiver_cases()
    byte_split = """blend(dst bytes,src const []byte,bias int) int:
 if dst.len==0||src.len==0: return bias
 dst[0]=src[0]
 bias
shift(cut *uint) int:
 *cut=0
 2
apply(data bytes,cut uint,n int) int:
"""
    for label, expr, conflict in (
        ("bytes and computed scalar", "n+2", False),
        ("bytes and changed boundary", "shift(&cut)", True),
    ):
        yield label, byte_split + f" blend(data[..cut],data[cut..],{expr})\n", conflict

    prefix = """merge(left []int,right const []int,n int) int:
 if left.len==0||right.len==0: return n
 left[0]+=right[0]+n
 left[0]
gain(x int) int: x+1
bias() int: 3
f(mid uint,ok bool) int:
 x int[4]=[4,8,16,32]
"""
    for label, expr in (
        ("computed", "mid as int+3"),
        ("branch", "if ok: 3 else: 6"),
        ("nested", "(if ok: 3 else: 6)+3"),
        ("call", "gain(bias())"),
    ):
        for form, args, overlap in (
            ("direct", f"x[..mid],x[mid..],{expr}", False),
            ("named", f"n={expr},right=x[mid..],left=x[..mid]", False),
            ("overlap", f"x[..mid],x[0..],{expr}", True),
        ):
            yield f"{label}_{form}", prefix + f" merge({args})\n", overlap
    for label, expr in (
        ("write", "if ok { mid=0; 3 } else: 6"),
        ("increment", "if ok { mid++; 3 } else: 6"),
    ):
        yield label, prefix + f" merge(left=x[..mid],n={expr},right=x[mid..])\n", True

    extra = prefix.replace("n int) int:", "n int,extra int) int:").replace("right[0]+n", "right[0]+n+extra")
    for label, expr, conflict in (
        ("two_reads", "gain(1)", False),
        ("cast_write", "(if ok { mid=0; 1 } else: 0) as int", True),
        ("nested_write", "gain(if ok { mid=0; 1 } else: 0)", True),
    ):
        yield label, extra + f" merge(left=x[..mid],n=bias(),extra={expr},right=x[mid..])\n", conflict
    view = prefix.replace("n int) int:", "n int,extra const []int) int:")
    view = view.replace("right[0]+n", "right[0]+n+extra[0]") + " y int[2]=[1,2]\n"
    for label, bound, conflict in (
        ("read_bound", "0", False),
        ("computed_bound", "mid-mid+1", False),
        ("call_bound", "gain(0)", False),
        ("write_bound", "(if ok { mid=0; 1 } else: 0)", True),
    ):
        yield label, view + f" merge(left=x[..mid],n=bias(),extra=y[{bound}..],right=x[mid..])\n", conflict

    for label, expr, conflict in (
        ("cast_index", "x[0]", False),
        ("cast_branch", "if ok: x[1] else: 0", False),
        ("cast_only_write", "if ok { mid=0; 1 } else: 0", True),
    ):
        yield label, prefix + f" merge(left=x[..mid],n=({expr}) as int,right=x[mid..])\n", conflict
    writers = prefix.replace("right const []int", "right []int").replace(" left[0]+=", " right[0]+=1\n left[0]+=")
    for label, expr, conflict in (
        ("writers_cast", "(mid+1) as int", False),
        ("writers_call", "gain(1)", False),
        ("writers_write", "(if ok { mid=0; 1 } else: 0) as int", True),
    ):
        yield label, writers + f" merge(left=x[..mid],n={expr},right=x[mid..])\n", conflict

    field = """struct Packet: words int[4]
merge(l []int,r const []int): l[0]+=r[0]
split(p *Packet,i uint):
"""
    direct = " merge(p.words[..i],p.words[i..])\n"
    for name, args, conflict in (
        ("direct", "p.words[..i],p.words[i..]", False),
        ("named", "r=p.words[..i],l=p.words[i..]", False),
        ("gap", "p.words[..1],p.words[2..]", False),
        ("same", "p.words[..i],p.words[..i]", True),
        ("overlap", "p.words[..3],p.words[2..]", True),
    ):
        yield "field_" + name, field + f" merge({args})\n", conflict
    inner = field.replace("struct Packet:", "struct Packet: page Page\nstruct Page:")
    nested = direct.replace("p.words", "p.page.words")
    yield "inline_field", inner + nested, False
    yield "indirect_field", inner.replace("page Page", "page *Page") + nested, True
    yield "slice_field", field.replace("int[4]", "[]int") + direct, True
    yield "saved_field", field + " r=p.words[..i]\n i=0\n merge(r,p.words[i..])\n", True
    yield "addressed_bound", field + " a=&i\n _=*a\n" + direct, True
    writers = field.replace("r const []int): l[0]+=r[0]", "r []int) { l[0]+=r[0]; r[0]=0 }")
    yield "field_writers", writers + direct, False
    yield "field_writers_overlap", writers + direct.replace("[..i]", "[i..]"), True
    computed = field.replace("r const []int)", "r const []int,n int)").replace("+=r[0]", "+=r[0]+n")
    computed = computed.replace("i uint):", "i uint,ok bool):")
    for name, expr, conflict in (
        ("read", "if ok: 1 else: 0", False),
        ("write", "if ok { i=0; 1 } else: 0", True),
    ):
        yield "field_" + name, computed + f" merge(l=p.words[..i],n={expr},r=p.words[i..])\n", conflict
    pair = computed.replace("r const []int", "r []int").replace(": l[0]+=", ":\n r[0]+=1\n l[0]+=")
    for label, expr, right, reject in (
        ("branch", "if ok: 1 else: 0", "i..", False),
        ("read", "if ok: p.words[1] else: 0", "i..", False),
        ("changed", "if ok { i=0; 1 } else: 0", "i..", True),
        ("overlap", "if ok: 1 else: 0", "..i", True),
    ):
        args = f"r=p.words[..i],n={expr},l=p.words[{right}]"
        yield "field_pair_" + label, pair + f" merge({args})\n", reject
    triple = pair.replace("r []int,n", "r,x []int,n").replace("r[0]+=1", "x[0]+=1\n r[0]+=1")
    for bound, conflict in (("3..", False), ("2..", True)):
        args = f"p.words[..1],p.words[1..3],p.words[{bound}],if ok: 1 else: 0"
        yield "three_writers_" + bound, triple + f" merge({args})\n", conflict
    extra = field.replace("r const []int", "r,x const []int").replace("+=r[0]", "+=r[0]+x[0]")
    yield "field_extra_overlap", extra + " merge(p.words[..i],p.words[i..],p.words[..])\n", True
    yield "field_extra_disjoint", extra + " merge(p.words[..i],p.words[i..],p.words[i..])\n", False


def main():
    binaries, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    (ROOT / "target").mkdir(exist_ok=True)
    failed = 0
    with tempfile.TemporaryDirectory(prefix="scfg_split_", dir=ROOT / "target") as folder:
        for total, (name, source, reject) in enumerate(cases(), 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            results = [check(binary, path) for binary in binaries]
            expected = Counter([("E132", len(source.splitlines()), 2)] if reject else [])
            if not matching_results(results) or results[0][:2] != (expected, 0):
                print("FAIL", name, [r[:2] for r in results], "expected", expected)
                failed += 1
    print(f"Split operands passed {total - failed}/{total} {mode} cases")
    return int(failed != 0)


if __name__ == "__main__":
    raise SystemExit(main())
