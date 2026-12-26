#!/usr/bin/env python3
"""Check loop invariant timing in both SCFG modes and both compilers."""
import argparse
from collections import Counter
import os
from pathlib import Path
import tempfile

from cases.limits import _BOUND_WHILE
from safety_cfg_parity import ROOT, compare
from test_scfg_coalesce_assign import shadow
from test_scfg_cutover_gate import check


def cases():
    # The post-check sees the binding after body defers and before its implicit close.
    yield "repair", _BOUND_WHILE + "  defer x=Leaf{i}\n  x.close()\n  continue\n", []
    yield "close", _BOUND_WHILE + "  defer x.close()\n  continue\n", [("E123", 10, 23)]

    # A temporary close makes each evaluated invariant observable through the loan of g.
    prefix = """mut g=0
struct Temp: n uint
Temp.close() uses state: g+=1
check() uses state:
 p=&g
"""
    stale = [("E130", 7, 5)]
    for name, loop, expected in (
        ("terminal", "for i..0 inv Temp{1}.n==1: break", stale),
        ("filtered_empty", "for i..0 if true inv Temp{1}.n==1: break", []),
        ("reject_filter", "for i..1 if false inv Temp{1}.n==1: break", []),
        ("one_item", "for i..1 if true inv Temp{1}.n==1: break", stale),
        ("one_inclusive", "for i..=0 inv Temp{1}.n==1: break", stale),
        ("empty_inclusive", "for i in 1..=0 inv Temp{1}.n==1: break", []),
        ("descending", "for i in 2..1 if true inv Temp{1}.n==1: break", []),
        # Renew the loan after entry to isolate the post-check.
        ("continue", "for i..=0 inv Temp{1}.n==1 { p=&g; continue }", stale),
        ("break", "for i..=0 inv Temp{1}.n==1 { p=&g; break }", []),
    ):
        yield name, prefix + " " + loop + "\n _=*p\n", expected

    yield "named", "const END uint=0\n" + prefix + " for i..END if true inv Temp{1}.n==1: break\n _=*p\n", []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, required=True)
    parser.add_argument("--selfhost", type=Path, required=True)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if os.path.samefile(*binaries):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    total = failures = 0
    with tempfile.TemporaryDirectory(prefix="scfg_inv_", dir=ROOT / "target") as folder:
        for name, source, expected in cases():
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            total += 1
            reports = [shadow(binary, path) for binary in binaries]
            compare(*reports)
            sites = Counter((d["code"], d["primary"]["line"], d["primary"]["col"])
                            for d in reports[0]["findings"])
            first, second = (check(binary, path) for binary in binaries)
            if first != second or first[1] or first[0] != sites or sites != Counter(expected):
                print("FAIL", name, expected, first[:2], second[:2], sites)
                failures += 1
    print(f"Loop invariants passed {total - failures}/{total} paired cases")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
