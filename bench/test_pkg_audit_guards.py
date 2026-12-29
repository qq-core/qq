#!/usr/bin/env python3
"""Check that the package audit reports only reached comparison operands."""

import argparse
import tempfile
from pathlib import Path

from test_pkg_audit import _expect, _report, _require
from test_pkg_audit_completeness import ROOT
from test_pkg_unsafe_policy import Project


def _guards(p):
    # Checked constants can rule out a path. A call or a parameter shadowing
    # a constant still needs both successors, including the call's own effects.
    p.package("calc", """const LIMIT=3
read(p *uint) uint uses mem: p[0]
run(p *uint) uint uses mem:
 if LIMIT<2||true==false: return p[1]
 if sizeof(read(p))==0: return p[2]
 if read(p)==0: return p[3]
 if 2<=LIMIT: return *p
 p[4]
count(p *uint,LIMIT uint) uint uses mem:
 if LIMIT<2: return p[5]
 _=LIMIT<2<1<p[6]
 _=1 in (0,1,p[7])
 _=1 in (LIMIT,p[8])
 if p[9]<256<1:
  return p[10]
 _=1 in (0,(if true: return *p else: 2),3)
 p[11]
""")
    (p.src / "main.qq").write_text("import calc\nentry(p *uint,n uint) uint uses mem: calc.run(p)+calc.count(p,n)\n")
    p.doc.write_text('name="client"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\ncalc=["mem"]\n')
    p.run("sync")
    p.both()
    sites = ((2, "read"), (6, "run"), (10, "count"), (13, "count"), (14, "count"))
    _report(p, [_expect("calc", "mem", *sites)], "granted")

    # The safety report deliberately visits both successors and all operands.
    source = p.src / "main.qq"
    for test in ("1 in (1,(trust { 3 }))", "3<2<(trust { 4 })"):
        source.write_text(f"late() uint: trust {{ 19 }}\nmain() uint:\n if {test}: return late()\n 8\n")
        report = p.run("safety", "src/main.qq")
        reachable = {s["fn"].rsplit(".", 1)[-1] for s in report["reachable_trust_sites"]}
        _require(reachable == {"main", "late"}, (test, reachable))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        _guards(Project(Path(tmp) / "guards", args.qq.resolve(), args.qqc.resolve()))
    print("PASS resolved comparison effects and conservative safety reporting")


if __name__ == "__main__":
    main()
