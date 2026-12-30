#!/usr/bin/env python3
"""Retain package origins when a pointer forms a slice of live storage."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from test_pkg_audit_global_storage import _verify
from test_pkg_audit_routes import ROOT

_ARRAY = "w=[a.make(),a.make(),b.make()]\n "
_CASES = (
    ("array base", "", _ARRAY + "s=w.ptr[0..3]\n s[2].read(p)", "b"),
    ("array first element", "", _ARRAY + "s=w.ptr[0..3]\n s[0].read(p)", "a"),
    ("address cursor", "", _ARRAY + "s=(&w[1])[0..2]\n s[1].read(p)", "b"),
    ("nonzero start", "", _ARRAY + "s=w.ptr[1..3]\n s[1].read(p)", "b"),
    ("copy cursor", "", _ARRAY + "q=w.ptr\n s=q[1..3]\n s[1].read(p)", "b"),
    ("nested slice", "", _ARRAY + "s=w.ptr[0..3]\n sub=s[1..3]\n sub[1].read(p)", "b"),
    ("record field backing", "struct Bag: items a.R[3]\n",
     "bag=Bag{[a.make(),a.make(),b.make()]}\n s=bag.items.ptr[0..3]\n s[2].read(p)", "b"),
    ("slice write updates live backing", "", _ARRAY + "q=&w[1]\n s=q[0..2]\n s[0]=b.make()\n w[1].read(p)", "b"),
    ("dynamic start from an interior pointer", "",
     "w=[a.make(),b.make(),c.make()]\n q=&w[1]\n s=q[*p%2..2]\n s[0].read(p)", "bc"),
    ("pointer extracted from a raw slice", "", _ARRAY + "q=&w[1]\n s=q[1..2]\n s.ptr[0].read(p)", "b"),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    qq = args.qq.resolve()
    with TemporaryDirectory(prefix="qq-audit-raw-slice-") as directory:
        folder = Path(directory)
        rows = [_verify(qq, folder / str(i), label, "", definitions, body + "\n", mounts, args.native)
                for i, (label, definitions, body, mounts) in enumerate(_CASES)]
    for row in rows:
        print(json.dumps(row, sort_keys=True), flush=True)
    if any(not row["exact"] for row in rows):
        raise AssertionError("wrong package audit provenance for a checked raw slice")
    print(f"PASS {len(rows)} raw slice package provenance cases")


if __name__ == "__main__":
    main()
