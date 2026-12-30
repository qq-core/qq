#!/usr/bin/env python3
"""Check package origins through typed storage that carries a byte address."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from test_pkg_audit_global_storage import _grant_free, _verify
from test_pkg_audit_routes import ROOT


_CASES = (
    ("empty subview with a runtime start", "", "", """w=[a.make(),b.make(),b.make(),b.make()]
 s=w[*p%4..3]
 empty=s[0..0]
 q=empty.ptr
 (*q).read(p)
""", "ab"),
    ("empty subview at a nonzero offset", "", "", """w=[a.make(),b.make(),b.make(),b.make()]
 s=w[*p%2..3]
 empty=s[1..1]
 q=empty.ptr
 (*q).read(p)
""", "b"),
    ("empty subview with a fixed start", "", "", """w=[a.make(),b.make(),c.make(),c.make()]
 s=w[1..*p%4]
 empty=s[0..0]
 q=empty.ptr
 (*q).read(p)
""", "b"),
    ("array return keeps a byte address", "", "encode(at *a.R) uint[2] uses mem: [0,at as uint]\n", """w=b.make()
 slots=encode(&w)
 q=slots[1] as *a.R
 (*q).read(p)
""", "b"),
    ("nested array return keeps a byte address", "",
     "encode(at *a.R) uint[2][2] uses mem: [[0,0],[0,at as uint]]\n", """w=b.make()
 slots=encode(&w)
 q=slots[1][1] as *a.R
 (*q).read(p)
""", "b"),
    ("global slots retain distinct addresses", "", """mut slots uint[2]=[0,0]
mut objects a.R[2]=[a.R{1},a.R{2}]
""", """objects[0]=a.make()
 objects[1]=b.make()
 slots[0]=(&objects[0]) as uint
 slots[1]=(&objects[1]) as uint
 q=slots[1] as *a.R
 (*q).read(p)
""", "b"),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    qq = args.qq.resolve()
    with TemporaryDirectory(prefix="qq-audit-address-") as directory:
        work = Path(directory)
        rows = [_verify(qq, work / str(i), *case, args.native) for i, case in enumerate(_CASES)]
        _grant_free(qq, work / "no-grants", args.native)
    for row in rows:
        print(json.dumps(row, sort_keys=True), flush=True)
    if any(not row["exact"] for row in rows):
        raise AssertionError("incorrect provenance for a checked address carrier")
    print(f"PASS {len(rows)} address carrier cases and grant-free typed pointers")


if __name__ == "__main__":
    main()
