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


def _constants(p):
    # The last membership operand is unreachable. A parameter with the
    # constant's spelling can still select either branch.
    p.package("calc", """const MODE="fast"
_late() str: trust { "slow" }
selected() uint:
 if MODE!="fast"||-1>=0: return trust { 1 }
 if (257 as byte)==(1 as byte)&&MODE in ("", "fast", _late()): return trust { 2 }
 trust { 3 }
dynamic(MODE str) uint:
 if MODE=="fast": return trust { 4 }
 trust { 5 }
enum Mode: plain,full
check(m Mode) uint:
 if Mode.plain==Mode.full: return trust { 6 }
 if m==Mode.full: return trust { 7 }
 match Mode.plain:
  Mode.full: trust { 8 }
  _: trust { 9 }
""")
    (p.src / "main.qq").write_text(
        'import calc\nentry(key str,m calc.Mode) uint: calc.selected()+calc.dynamic(key)+calc.check(m)\n')
    p.doc.write_text('name="client"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\ncalc=["trust"]\n')
    p.run("sync")
    p.both()
    sites = ((5, "selected"), (8, "dynamic"), (9, "dynamic"), (13, "check"), (16, "check"))
    _report(p, [_expect("calc", "trust", *sites)], "granted")


def _match(p):
    # The parameter shadows HIGH. Both of its arms can run.
    p.package("calc", """const HIGH byte=255
const LOW i8= -128
_dead() uint: trust { 0 }
_high() uint: trust { 1 }
_low() uint: trust { 2 }
_cast() uint: trust { 3 }
choose() uint:
 a=match HIGH { 0..255: _dead(), HIGH: _high(), _: _dead() }
 b=match LOW { -128..0: _low(), _: _dead() }
 c=match (257 as byte) { 1: _cast(), _: _dead() }
 a+b+c
either(HIGH byte) uint:
 match HIGH {
  255: trust { 4 }
  _: trust { 5 }
 }
nested() uint:
 w=[1,2]
 for i,x in w if i==1:
  for j,y in w[..1]: return match i { 1: trust { x+y }, _: _dead() }
 0
const WORD="go"
selected() uint:
 for i in 2..=4 if 2<i<5:
  if i==3: continue
  return match i { 4: match "go" { WORD: trust { 6 }, _: _dead() }, _: _dead() }
 _dead()
dynamic(WORD str) uint:
 match WORD {
  "go": trust { 7 }
  _: trust { 8 }
 }
late() uint:
 for i..257 if i==256: return trust { 9 }
 0
leave() uint:
 for i..1:
  for j..2 if (if j==1: break else: false): return _dead()
  return _dead()
 trust { 10 }
skip() uint:
 for i..2:
  for j,x in [1,2] if (if j==i: continue else: false): return _dead()
  return _dead()
 trust { 11 }
indexed() uint:
 for i in (1<<1)..4:
  if i*2%4==3: return _dead()
  for j in i..i+(1 as uint) if j+1==4:
   return match j/2 { 1: trust { 12 }, _: _dead() }
 _dead()
wrapped() uint:
 for i..1 if i - 1>0&&1<<65==2: return trust { 13 }
 _dead()
unknown(n uint) uint:
 for i..1 if i+n==1: return trust { 14 }
 trust { 15 }
""")
    (p.src / "main.qq").write_text("""import calc
entry(n byte,key str) uint:
 a=calc.choose()+calc.either(n)+calc.nested()
 b=calc.selected()+calc.dynamic(key)+calc.late()+calc.leave()+calc.skip()
 a+b+calc.indexed()+calc.wrapped()+calc.unknown(n as uint)
""")
    p.doc.write_text('name="client"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\ncalc=["trust"]\n')
    p.run("sync")
    p.both()
    sites = ((4, "_high"), (5, "_low"), (6, "_cast"), (14, "either"), (15, "either"), (20, "nested"),
             (26, "selected"), (30, "dynamic"), (31, "dynamic"), (34, "late"),
             (40, "leave"), (45, "skip"), (50, "indexed"), (53, "wrapped"), (56, "unknown"), (57, "unknown"))
    _report(p, [_expect("calc", "trust", *sites)], "granted")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        for case in (_guards, _constants, _match):
            case(Project(Path(tmp) / case.__name__, args.qq.resolve(), args.qqc.resolve()))
    print("PASS resolved comparison and match effects and conservative safety reporting")


if __name__ == "__main__":
    main()
