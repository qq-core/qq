#!/usr/bin/env python3
"""Check receiver provenance through slices, projected writes, and resolved calls."""

import argparse
from pathlib import Path
import tempfile

from test_pkg_audit_routes import ROOT, _RECEIVER_IMPORTS, check_receiver, packages
from pkg_audit_fixture import AuditProject as Project


_ARRAY = "w=[a.make(),b.make(),c.make()]\n "
_ROUTED = "w=[a.make(),c.make(),a.make()]\n "
_INDEX_READS = (
    ("w[*p%2]", "ab"),
    ("w[*p/4]", "abc"),
    ("w[..][*p%2]", "ab"),
    ("w[1..][*p%1]", "b"),
    ("w[..2][*p%3]", "ab"),
    ("w[..][0]", "a"),
    ("w[1..][0]", "b"),
    ("w[1..2][0]", "b"),
    ("w[1..][1..][0]", "c"),
    ("w[..2][*p%2]", "ab"),
    ("w[*p%2..2][0]", "ab"),
    ("w[*p%2..2][1]", "b"),
    ("(if *p==1: w[1..2] else: w[1..])[0]", "b"),
    ("(if *p==1: w[1..2] else: w[1..])[1]", "c"),
)
_WRITES = (
    ("w=[a.make(),a.make()]\n w[1]=b.make()\n w[1]", "b"),
    ("w=[a.make(),a.make(),c.make()]\n w[*p%2]=b.make()\n w[1]", "ab"),
    ("w=(a.make(),a.make())\n w.1=b.make()\n w.1", "b"),
    ("w=Wrap{a.make(),a.make()}\n w.r=b.make()\n w.r", "b"),
    ("w=Wrap{b.make(),a.make()}\n w.r", "b"),
    ("r=a.make()\n q=&r\n *q=b.make()\n (*q)", "b"),
    ("r=a.make()\n q=&r\n z=q\n *z=b.make()\n (*z)", "b"),
    ("w=[a.make(),a.make()]\n v=w[1..]\n v[0]=b.make()\n w[1]", "b"),
    ("w=[a.make(),a.make()]\n w[1..][0]=b.make()\n w[1]", "b"),
    ("w=[a.make(),a.make()]\n if true:\n  v=w[1..]\n  defer {v[0]=b.make()}\n w[1]", "b"),
    ("w=[a.make(),a.make(),a.make()]\n v=w[1..]\n v[1..][0]=b.make()\n w[2]", "b"),
    ("w=[a.make(),a.make(),c.make()]\n v=w[1..]\n v[*p%2]=b.make()\n w[0]", "a"),
    ("w=[a.make(),a.make(),c.make()]\n v=w[1..]\n v[*p%2]=b.make()\n w[1]", "ab"),
)
_POINTER_WRITES = (
    (_ROUTED + "q=&w[1]\n q[1]=b.make()\n w[2]", "b"),
    (_ROUTED + "q=&w[0]\n q[*p%2]=b.make()\n w[1]", "bc"),
    # An unaligned byte address has no checked record projection.
    (_ROUTED + "q=&w[0]\n *(q+1)=b.make()\n w[1]", "abc"),
    (_ROUTED + "q=&w[1]\n q[*p%2]=b.make()\n w[0]", "a"),
    (_ROUTED + "q=&w[*p%2]\n q[1]=b.make()\n w[1]", "bc"),
    (_ROUTED + "q=&w[1]\n *(q-8)=b.make()\n w[0]", "b"),
    (_ROUTED + "q=&w[1]\n *(q+(-8))=b.make()\n w[0]", "b"),
    (_ROUTED + "q=&w[0]\n *(sizeof(w[0])+q)=b.make()\n w[1]", "b"),
    (_ROUTED + "q=(&w[0]) as *byte\n v=(q+8) as *a.R\n *v=b.make()\n w[1]", "b"),
    (_ROUTED + "q=&w[0]\n q+=8\n *q=b.make()\n w[1]", "b"),
    (_ROUTED + "q=&w[0]\n n=q as uint\n n+=8\n v=n as *a.R\n *v=b.make()\n w[1]", "b"),
    (_ROUTED + "n=(&w[0]) as uint\n mask=~n\n q=(~mask) as *a.R\n q[1]=b.make()\n w[1]", "b"),
    (_ROUTED + "n=(&w[1]) as int\n neg=-n\n q=(-neg) as *a.R\n q[1]=b.make()\n w[2]", "b"),
    (_ROUTED + "q=(&w) as *a.R\n q[0]=b.make()\n w[0]", "b"),
    (_ROUTED + "q=(&w) as *a.R\n q[0]=b.make()\n w[1]", "c"),
    ("w=[Wrap{a.make(),a.make()},Wrap{c.make(),a.make()}]\n q=&w[0].r\n *(q+16)=b.make()\n w[1].r", "b"),
    ("w=Wrap{a.make(),c.make()}\n q=&w.r\n *(q+8)=b.make()\n w.s", "b"),
)
_DEEP_RECORD = "".join(f"part{i}() Wrap: part{i + 1}()\n" for i in range(26))
_DEEP_RECORD += "part26() Wrap: Wrap{b.make(),1}\n"
_OPAQUE = (
    (_DEEP_RECORD, "part0().r", "abc"),
    ("extern fill(dst *Wrap) uses mem\n", "w=Wrap{b.make(),1}\n fill(&w)\n w.r", "abc"),
    ("extern fill(dst *Wrap) uses mem\n", "w=Wrap{c.make(),1}\n fill(&w)\n w.r=b.make()\n w.r", "b"),
    ("extern fill(dst const *Wrap) uses mem\n", "w=Wrap{b.make(),1}\n fill(&w)\n w.r", "b"),
    ("rec(n uint) ?Wrap:\n if n==0: return Wrap{b.make(),1}\n rec(n-1)\n",
     "w=rec(30) ?? Wrap{b.make(),1}\n w.r", "abc"),
)
_RESULTS = (
    ("copy(r a.R) a.R: r\n", "copy(b.make())", "b"),
    ("second(r,s a.R) a.R: s\n", "second(s=b.make(),r=a.make())", "b"),
    ("pick() a.R: b.make()\n", "pick()", "b"),
    ("pick() a.R: b.make()\n", "f=pick\n f()", "b"),
    ("", "v=b.pair()\n v.1", "b"),
    ("", "f=b.pair\n v=f()\n v.1", "b"),
    ("", "v=b.make().pair2()\n v.1", "b"),
    ("pair() (a.R,(a.R,a.R)): (a.make(),(b.make(),c.make()))\n", "v=pair()\n v.1.1", "c"),
    ("", "pair=|| (a.make(),b.make())\n v=pair()\n v.1", "b"),
    ("pick(p *uint) a.R: if *p==0: b.make() else: c.make()\n", "pick(p)", "bc"),
    ("pick() a.R:\n r=b.make()\n defer {r=c.make()}\n return r\n", "pick()", "b"),
    ("pick() a.R:\n r=b.make()\n defer {r=c.make()}\n r\n", "pick()", "b"),
    ("first(r a.R,flag uint) a.R: r\n", "r=b.make()\n first(r,if true {r=c.make(); 1} else: 0)", "b"),
    ("choose(flag uint,r a.R) a.R: r\n", "r=b.make()\n choose(r=r,flag=if true {r=c.make(); 1} else: 0)", "b"),
)
_UPDATE = "if true {r=c.make(); a.make()} else: a.make()"
_SNAPSHOTS = (
    ("first(w (a.R,a.R)) a.R: w.0\n", "first((r," + _UPDATE + "))"),
    ("first(w a.R[2]) a.R: w[0]\n", "first([r," + _UPDATE + "])"),
    ("first(w Wrap) a.R: w.r\n", "first(Wrap{r " + _UPDATE + "})"),
)
_READ = "read(r a.R,p *uint) uint uses mem: r.read(p)\n"
_CALLS = (
    (_READ, "read(b.make(),p)", "b"),
    (_READ, "read(b.make(),p)+read(c.make(),p)", "bc"),
    (_READ + "wrap(r a.R,p *uint) uint uses mem: read(r,p)\n", "wrap(b.make(),p)", "b"),
    (_READ, "f=|| {read(b.make(),p)}; g=|| {read(c.make(),p)}\n f()+g()", "bc"),
    ("read(p *uint,r a.R=b.R{1}) uint uses mem: r.read(p)\n", "read(p)", "b"),
)
_POINTER_CALLS = (
    ("move_address(n uint) uint: n+8\n",
     _ROUTED + "q=&w[0]\n v=move_address(q as uint) as *a.R\n *v=b.make()\n w[1].read(p)", "b"),
    ("replace(q *byte) uses mem {v=(q+8) as *a.R; *v=b.make()}\n",
     _ROUTED + "replace((&w[0]) as *byte)\n w[1].read(p)", "b"),
    ("move_address(q *a.R) *byte uses mem: (q as *byte)+8\n",
     _ROUTED + "v=move_address(&w[0]) as *a.R\n *v=b.make()\n w[1].read(p)", "b"),
)

_LOOP_CALLS = (
    ("""read_second(w []a.R,p *uint) uint uses mem:
 for i,q in w if i>0: return q.read(p)
 0
""", "r=c.make()\n w=[a.make(),b.make()]\n _=read_second(w[..],p)\n r.read(p)", "bc"),
    ("""type Failure=failed
publish(dst *a.R,w []a.R) uint!Failure:
 for i,q in w if i>0:
  *dst=q
  fail failed
 0
""", "r=c.make()\n w=[a.make(),b.make()]\n publish(&r,w[..]) catch {failed: r.read(p)}", "b"),
)

_ITERATIONS = (
    ("for q in w[1..2]: return q.read(p)\n 0", "b"),
    ("for q in w: return q.read(p)\n 0", "a"),
    ("for i,q in w { if i==0: continue; return q.read(p) }\n 0", "b"),
    ("for i,q in w if i>0: return q.read(p)\n 0", "b"),
    ("empty [0]a.R=[]\n for q in empty if q.read(p)==0: return c.R{4}.read(p)\n 0", ""),
    ("for q in w[1..1] if q.read(p)==0: return c.R{4}.read(p)\n 0", ""),
    ("for q in w[1..2] if q.read(p)==0: return c.R{4}.read(p)\n 0", "bc"),
    ("for q in w[1..2] if (if true { _=q.read(p); false } else: false): return c.R{4}.read(p)\n 0", "b"),
    ("sum=0\n for q in w[1..] { sum+=q.read(p); continue }\n sum", "bc"),
    ("v=w[..2]\n sum=0\n for q in v { v=w[1..]; sum+=q.read(p) }\n sum", "ab"),
    ("for q in w[*p%2..2]: return q.read(p)\n 0", "ab"),
    ("for i,q in w[..2] { for j,h in w[1..] if i==1&&j==0: return h.read(p) }\n 0", "b"),
)


def _case(p, main, source, routes, sync=False):
    main.write_text(source)
    if sync:
        p.run("sync")
    check = p.run("check")
    if check.get("ok") is not True:
        raise AssertionError((source, check))
    check_receiver(p, source, routes)


def verify(p):
    main = packages(p, False)
    helper = p.base / "outer/bridge/leaf/helper.qq"
    helper.write_text(helper.read_text() + "pair() (R,R): (make(),make())\nR.pair2() (R,R): (R{1},R{2})\n")
    header = _RECEIVER_IMPORTS + "struct Wrap: r,s a.R\n"
    entry = "main() uint uses mem:\n x=9\n p=&x\n _=a.safe(p)+b.safe(p)+c.safe(p)\n "
    cases = (
        *(("", _ARRAY + body, routes) for body, routes in _INDEX_READS),
        *(("", body, routes) for body, routes in (*_WRITES, *_POINTER_WRITES)),
        *_RESULTS,
        *((decl, "r=b.make()\n " + body, "b") for decl, body in _SNAPSHOTS),
    )
    for i, (decl, body, routes) in enumerate(cases):
        _case(p, main, header + decl + entry + body + ".read(p)\n", routes, sync=i == 0)
    header_opaque = _RECEIVER_IMPORTS + "struct Wrap: r a.R, marker uint\n"
    for decl, body, routes in _OPAQUE:
        _case(p, main, header_opaque + decl + entry + body + ".read(p)\n", routes)
    decl = "struct Pair: first,second a.R[2]\n"
    body = "w=Pair{[a.make(),a.make()],[c.make(),c.make()]}\n q=&w.first[1]\n *(q+8)=b.make()\n w.second[0].read(p)\n"
    _case(p, main, header + decl + entry + body, "b")
    for decl, body, routes in (*_CALLS, *_POINTER_CALLS, *_LOOP_CALLS):
        _case(p, main, header + decl + entry + body + "\n", routes)
    # Audit preserves the missing grant row while normal checks enforce it.
    body, routes = _POINTER_WRITES[0]
    source = header + entry + body + ".read(p)\n"
    main.write_text(source)
    manifest = p.doc.read_text()
    p.doc.write_text(manifest.replace('leaf=["all"]\n', ""))
    before = p.snapshot()
    try:
        p.run("check", fail=("leaf", "[allow-unsafe]"))
        check_receiver(p, source, routes)
        if p.snapshot() != before:
            raise AssertionError("Audit changed the manifest or lockfile")
    finally:
        p.doc.write_text(manifest)
    for body, routes in _ITERATIONS:
        _case(p, main, header + entry + "w=[a.R{1},b.R{2},c.R{4}]\n " + body + "\n", routes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    qq = args.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq-audit-places-") as tmp:
        verify(Project(Path(tmp), qq, qq))
    print("PASS package audit slice and projected receiver origins")
