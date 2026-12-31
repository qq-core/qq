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


def cases():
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
        ("writers_call", "gain(1)", True),
        ("writers_write", "(if ok { mid=0; 1 } else: 0) as int", True),
    ):
        yield label, writers + f" merge(left=x[..mid],n={expr},right=x[mid..])\n", conflict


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
