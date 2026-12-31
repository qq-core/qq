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


def _computed(p):
    # Keep the evaluated call even when its comparison has a fixed result.
    # The match and the failed chain both skip their final operand.
    p.package("calc", """_mark(f bool) bool: trust { f }
_skip() bool: trust { false }
plain(f bool) uint:
 if (f&&false)==true: return trust { 1 }
 if true!=(_mark(f)||true): return trust { 2 }
 if false<=(f&&true)==true: return trust { 3 }
 trust { 4 }
member(f bool) uint:
 if (f||true) in (false,true,_skip()): return trust { 5 }
 trust { 6 }
chain(f bool) uint:
 if (f&&false)<(f||true)==false==_skip(): return trust { 7 }
 if f<false||false==f==(_probe()||true)==_skip(): return trust { 9 }
 if f in (true,false,_skip()): return trust { 8 }
 trust { 10 }
_probe() bool: trust { true }
_change(p *uint) uint:
 *p=9
 trust { 8 }
same(x uint,n f64) uint:
 if x!=x||0<=x<x: return trust { 11 }
 if !(x in (3,x+1,x,_change(&x))): return trust { 12 }
 if n!=n: return trust { 13 }
 if x in (_change(&x),x): return trust { 14 }
 trust { 15 }
""")
    (p.src / "main.qq").write_text(
        "import calc\nentry(f bool,x uint,n f64) uint: calc.plain(f)+calc.member(f)+calc.chain(f)+calc.same(x,n)\n")
    p.doc.write_text('name="client"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\ncalc=["trust"]\n')
    p.run("sync")
    p.both()
    sites = ((1, "_mark"), (6, "plain"), (7, "plain"), (9, "member"), (14, "chain"), (16, "_probe"),
             (19, "_change"), (23, "same"), (24, "same"), (25, "same"))
    _report(p, [_expect("calc", "trust", *sites)], "granted")


def _integer_limits(p):
    # The call runs even though no byte result exceeds 255. Equality
    # can match an interior value and a strict bound can fail at the edge.
    p.package("calc", """_read(x byte) byte: trust { x }
limits(x byte,s i8,n uint) uint:
 if 255<_read(x)||n<0||!(-128<=s<=127): return trust { 1 }
 if x==(300 as u16)||(-1 as i16)>=x: return trust { 2 }
 if s==0: return trust { 3 }
 if x<255: return trust { 4 }
 trust { 5 }
""")
    (p.src / "main.qq").write_text("import calc\nentry(x byte,s i8,n uint) uint: calc.limits(x,s,n)\n")
    p.doc.write_text('name="client"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\ncalc=["trust"]\n')
    p.run("sync")
    p.both()
    _report(p, [_expect("calc", "trust", (1, "_read"), (5, "limits"), (6, "limits"), (7, "limits"))], "granted")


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
arithmetic(x i8) uint:
 if ((255 as byte)+(1 as byte))>>(1 as byte)!=0: return trust { 10 }
 if (0 as i16)<=(127 as i8)+(1 as i8): return trust { 11 }
 if ((-7) as i16)%(3 as byte)!=-1: return trust { 12 }
 if x+(1 as i8)<0: return trust { 13 }
 trust { 14 }
_late_byte() byte: trust { 0 as byte }
converted() uint:
 if 1 in (((255+2) as i8),_late_byte()):
  for i in 0..2:
   if (i as byte)>2: return trust { 15 }
  if ((4 as byte)>>(1 as uint))==2&&-((2 as int)+(3 as int))==-5: return trust { 16 }
 trust { 17 }
""")
    (p.src / "main.qq").write_text(
        'import calc\nentry(key str,m calc.Mode,x i8) uint: calc.selected()+calc.dynamic(key)+calc.check(m)+calc.arithmetic(x)+calc.converted()\n')
    p.doc.write_text('name="client"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\ncalc=["trust"]\n')
    p.run("sync")
    p.both()
    sites = ((5, "selected"), (8, "dynamic"), (9, "dynamic"), (13, "check"), (16, "check"),
             (21, "arithmetic"), (22, "arithmetic"), (28, "converted"))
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
_mark() uint[2]: trust { [1,2] }
fixed() uint:
 if _mark().len+1!=3: return _dead()
 for i in _mark().len..2: return _dead()
 match _mark().len:
  2: trust { 16 }
  _: _dead()
""")
    (p.src / "main.qq").write_text("""import calc
entry(n byte,key str) uint:
 a=calc.choose()+calc.either(n)+calc.nested()
 b=calc.selected()+calc.dynamic(key)+calc.late()+calc.leave()+calc.skip()
 a+b+calc.indexed()+calc.wrapped()+calc.unknown(n as uint)+calc.fixed()
""")
    p.doc.write_text('name="client"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\ncalc=["trust"]\n')
    p.run("sync")
    p.both()
    sites = ((4, "_high"), (5, "_low"), (6, "_cast"), (14, "either"), (15, "either"), (20, "nested"),
             (26, "selected"), (30, "dynamic"), (31, "dynamic"), (34, "late"),
             (40, "leave"), (45, "skip"), (50, "indexed"), (53, "wrapped"), (56, "unknown"), (57, "unknown"),
             (58, "_mark"), (63, "fixed"))
    _report(p, [_expect("calc", "trust", *sites)], "granted")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        for case in (_guards, _computed, _integer_limits, _constants, _match):
            case(Project(Path(tmp) / case.__name__, args.qq.resolve(), args.qqc.resolve()))
    print("PASS resolved comparison and match effects and conservative safety reporting")


if __name__ == "__main__":
    main()
