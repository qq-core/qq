#!/usr/bin/env python3
"""Check which caller slots and package routes reach each audited call exit."""

import argparse
from pathlib import Path
import tempfile

from test_pkg_audit_routes import ROOT, _RECEIVER_IMPORTS, check_receiver, packages
from pkg_audit_fixture import AuditProject as Project


_ENTRY = """exercise(input *uint) uint uses mem:
 _=a.safe(input)+b.safe(input)+c.safe(input)
 """
_MAIN = "\nmain() uint uses mem:\n n=9\n exercise(&n)\n"
_ERROR = "type Failure=failed\n"
_FAILURES = (
    ("caught failure reads only the failure state", _ERROR + """replace(dst *a.R,flag *uint) uint!Failure:
 if *flag==9:
  *dst=b.make()
  fail failed
 *dst=c.make()
 1
""", "r=a.make()\n replace(&r,input) catch {failed: r.read(input)}", "b"),
    ("propagation retains the last write on its path", _ERROR + """validate(flag *uint) uint!Failure:
 if *flag==9: fail failed
 1
replace(dst *a.R,flag *uint) uint!Failure:
 *dst=b.make()
 _=validate(flag)?
 *dst=c.make()
 1
""", "r=a.make()\n _=replace(&r,input) catch {failed: 0}\n r.read(input)", "bc"),
    ("failure runs deferred caller writes", _ERROR + """replace(dst *a.R) uint!Failure:
 defer {*dst=c.make()}
 *dst=b.make()
 fail failed
""", "r=a.make()\n replace(&r) catch {failed: r.read(input)}", "c"),
)
_WRITES = (
    ("early guard preserves the original slot", """replace(dst *a.R,flag *uint):
 *flag!=9 else return
 *dst=b.make()
""", "r=a.make()\n replace(&r,input)\n r.read(input)", "ab"),
    ("a copied return precedes deferred cleanup", """replace(dst *a.R) a.R:
 defer {*dst=c.make()}
 *dst=b.make()
 return *dst
""", "r=a.make()\n s=replace(&r)\n s.read(input)+r.read(input)", "bc"),
    ("a returned alias still reaches its caller", "forward(dst *a.R) *a.R: dst\n",
     "r=a.make()\n p=forward(&r)\n *p=b.make()\n p.read(input)", "b"),
    ("callee writes through a nested pointer", """struct Wrap: dst *a.R
replace(w Wrap): *w.dst=b.make()
""", "r=a.make()\n replace(Wrap{&r})\n r.read(input)", "b"),
    ("method updates the actual receiver", """struct Wrap: value a.R
Wrap.replace(): value=b.make()
""", "w=Wrap{a.make()}\n w.replace()\n w.value.read(input)", "b"),
    ("calls with addresses do not exhaust the cache", "replace(dst *a.R): *dst=b.make()\n",
     "r=a.make()\n" + " replace(&r)\n r=a.make()\n" * 16 + " replace(&r)\n r.read(input)", "b"),
    ("a conditional target may leave the slot alone", """first(dst *a.R): *dst=b.make()
second(dst *a.R): return
""", "r=a.make()\n f=if *input==9: first else: second\n f(&r)\n r.read(input)", "ab"),
)
_OPAQUE = (
    ("mutable opaque parameter loses only its own value", "extern replace(dst *a.R) uses mem\n",
     "w=[a.make(),c.make()]\n replace(&w[0])\n w[0].read(input)", "abc"),
    ("opaque writes preserve distinct backing slots", "extern replace(dst *a.R) uses mem\n",
     "w=[a.make(),c.make()]\n replace(&w[0])\n w[1].read(input)", "c"),
    ("a read-only opaque parameter preserves its value", "extern inspect(dst const *a.R) uses mem\n",
     "r=a.make()\n inspect(&r)\n r.read(input)", "a"),
)
_ASSIGN = "r=a.make()\n s=c.make()\n p=&r\n *p=if true {p=&s; b.make()} else: a.make()\n "
_PLACES = (
    ("a store keeps its first evaluated address", "", _ASSIGN + "r.read(input)", "b"),
    ("a store leaves the rebind target unchanged", "", _ASSIGN + "s.read(input)", "c"),
)


def verify(project):
    main = packages(project, False)
    failures = []
    for i, (label, decl, body, routes) in enumerate((*_FAILURES, *_WRITES, *_OPAQUE, *_PLACES)):
        source = _RECEIVER_IMPORTS + decl + _ENTRY + body + _MAIN
        main.write_text(source)
        if i == 0:
            project.run("sync")
        try:
            status = project.run("check")
            if status.get("ok") is not True:
                raise AssertionError(status)
            check_receiver(project, source, routes)
        except AssertionError as exc:
            failures.append((label, exc))
    if failures:
        raise AssertionError(failures)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    qq = args.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq-audit-call-frames-") as folder:
        verify(Project(Path(folder), qq, qq))
    print("PASS package audit call frames and evaluated places")
