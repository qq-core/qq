#!/usr/bin/env python3
"""Retain the checked receiver and caller state at automatic close sites."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from pkg_audit_fixture import AuditProject
from test_pkg_audit import _report
from test_pkg_audit_global_storage import _run, _verify
from test_pkg_audit_routes import ROOT, packages

POINTER_CLOSE = """struct Closer:
 target *a.R
 replacement a.R
Closer.close(): *target=replacement
"""
POINTER_BODY = """slot=b.R{5}
 seen=0
 if true:
  defer { if slot.x==7: seen=Wrap{slot}.item.read(p) else: seen=23 }
  use g=Closer{&slot c.R{7}}
  _=g.replacement.x
 seen
"""


CLOSE = """struct Closer: item a.R
Closer.close() uses state: b.saved=item
"""
FAILURE = """type Failure=stop
decide(flag *uint) uint!Failure:
 if *flag==9: fail stop
 1
"""
READ_OUTER = """if a.saved.x!=7: return 23
 Wrap{a.saved}.item.read(p)
"""
_CASES = (
    ("nested normal fallthrough", "", CLOSE, """b.saved=b.R{5}
 if true:
  use g=Closer{c.R{7}}
  _=g.item.x
 """ + READ_OUTER, "c"),
    ("return reaches the caller after closing", "", CLOSE + """adjust(value a.R) uint uses state:
 use g=Closer{value}
 return g.item.x
""", """b.saved=b.R{5}
 if adjust(c.R{7})!=7: return 22
 """ + READ_OUTER, "c"),
    ("explicit fail reaches a catcher after closing", "", CLOSE + """type Failure=stop
adjust(value a.R) uint!Failure uses state:
 use g=Closer{value}
 _=g.item.x
 fail stop
""", """b.saved=b.R{5}
 adjust(c.R{7}) catch {stop: if a.saved.x==7: Wrap{a.saved}.item.read(p) else: 23}
""", "c"),
    ("propagated fail reaches an outer catcher after closing", "",
     CLOSE + FAILURE + """relay(value a.R,flag *uint) uint!Failure uses state:
 use g=Closer{value}
 _=g.item.x
 decide(flag)?
""", """b.saved=b.R{5}
 relay(c.R{7},p) catch {stop: if a.saved.x==7: Wrap{a.saved}.item.read(p) else: 23}
""", "c"),
    ("a successful operand sees the state before closing", "",
     CLOSE + FAILURE + """relay(value a.R,flag,probe *uint) uint!Failure uses state mem:
 use g=Closer{value}
 _=g.item.x
 _=decide(flag)?
 if a.saved.x!=5: return 23
 Wrap{a.saved}.item.read(probe)
""", """b.saved=b.R{5}
 flag=0
 result=relay(c.R{7},&flag,p) catch {stop: 22}
 if a.saved.x!=7: return 24
 result
""", "b"),
    ("optional early return leaves the present successor unchanged", "", CLOSE + """decide(flag *uint) ?uint:
 if *flag==9: none else: 1
relay(value a.R,flag,probe *uint) ?uint uses state mem:
 use g=Closer{value}
 _=g.item.x
 _=decide(flag)?
 if a.saved.x!=5: return 23
 Wrap{a.saved}.item.read(probe)
""", """b.saved=b.R{5}
 flag=0
 result=relay(c.R{7},&flag,p) ?? 22
 if a.saved.x!=7: return 24
 result
""", "b"),
    ("the pointer form closes the pointed-to receiver", "", CLOSE + """adjust(value a.R) uses state:
 closer=Closer{value}
 use g=&closer
 _=g.item.x
""", """b.saved=b.R{5}
 adjust(c.R{7})
 """ + READ_OUTER, "c"),
    ("an older defer runs after the managed close", "", CLOSE + """adjust(value a.R) uses state:
 defer { b.saved=a.R{8} }
 use g=Closer{value}
 _=g.item.x
""", """b.saved=b.R{5}
 adjust(c.R{7})
 if a.saved.x!=8: return 23
 Wrap{a.saved}.item.read(p)
""", "a"),
    ("a younger defer runs before the managed close", "", CLOSE + """adjust(value a.R) uses state:
 use g=Closer{value}
 defer { b.saved=a.R{8} }
 _=g.item.x
""", """b.saved=b.R{5}
 adjust(c.R{7})
 """ + READ_OUTER, "c"),
    ("the oldest of two managed closes writes last", "", CLOSE + """adjust(later a.R,earlier a.R) uses state:
 use first=Closer{earlier}
 use second=Closer{later}
 _=first.item.x+second.item.x
""", """b.saved=b.R{5}
 adjust(a.R{8},c.R{7})
 """ + READ_OUTER, "c"),
    ("break closes the loop binding before the following read", "", CLOSE, """b.saved=b.R{5}
 if true:
  use outer_guard=Closer{a.R{8}}
  _=outer_guard.item.x
  for _..1:
   use inner_guard=Closer{c.R{7}}
   _=inner_guard.item.x
   break
  if a.saved.x!=7: return 23
  return Wrap{a.saved}.item.read(p)
 0
""", "c"),
    ("continue closes a loop binding on each iteration", "", CLOSE, """b.saved=b.R{5}
 for _..1:
  use g=Closer{c.R{7}}
  _=g.item.x
  continue
 """ + READ_OUTER, "c"),
    ("a failed initializer never registers its managed close", "", CLOSE + """type Failure=stop
load() Closer!Failure: fail stop
relay() uint!Failure uses state:
 use prior=Closer{c.R{7}}
 _=prior.item.x
 use later=load()?
 later.item.x
""", """b.saved=b.R{5}
 relay() catch {stop: if a.saved.x==7: Wrap{a.saved}.item.read(p) else: 23}
""", "c"),
    ("a typed pointer write reaches an older defer", "", POINTER_CLOSE, POINTER_BODY, "c"),
    ("close reads the receiver after its field changes", "", """struct Reader:
 item a.R
 ptr *uint
Reader.close() uses mem: _=item.read(ptr)
""", """if true:
  use g=Reader{b.R{5} p}
  g.item=c.R{7}
  if g.item.x!=7: return 23
 n
""", "c"),
)


def _guard_after_close(qq, folder, native):
    project = AuditProject(folder, qq, qq)
    src = """struct Set: dst *bool
Set.close(): *dst=true
"""
    expected = []
    for name, guard in (("automatic", "if true:\n  g=Set{&x}"),
                        ("managed", "if true:\n  use g=Set{&x}"),
                        ("payload", "if g=Set{&x} as ?Set:")):
        src += f"""{name}() uint:
 x=false
 {guard}
  _=g.dst
  if x: return 2
 if x: return trust {{ 1 }}
 0
"""
        expected.append({"file": "src/lib.qq", "line": len(src.splitlines()) - 1, "function": "calc." + name})
    project.package("calc", src)
    project.doc.write_text('name="client"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\ncalc=["trust"]\n')
    (project.src / "main.qq").write_text("import calc\nmain() uint: calc.automatic()+calc.managed()+calc.payload()\n")
    project.run("sync")
    before = project.snapshot()
    audit = project.run("pkg-audit")
    project.unchanged(before)
    _run(project, [qq, "run", "-t", "interp"], 3)
    if native:
        executable = folder / "verified"
        _run(project, [qq, "build", "--release", "--verify-output", "-t", "x86_64-linux", "-o", executable], 0)
        _run(project, [executable], 3)
    wanted = [{"package": "calc", "capability": "trust", "required_by": expected}]
    return {"case": "close changes a branch guard", "expected": wanted, "actual": audit, "exact": wanted == audit}


def _grant_free(qq, folder, native):
    project = AuditProject(folder, qq, qq)
    main = packages(project, False)
    helper = folder / "outer/bridge/leaf/helper.qq"
    helper.write_text("""struct Closer: target *uint
Closer.close(): *target=9
""", encoding="utf-8")
    main.write_text("""import leaf/helper as leaf
main() uint:
 value=1
 if true:
  use guard=leaf.Closer{&value}
  _=*guard.target
 value
""", encoding="utf-8")
    project.doc.write_text(project.doc.read_text().split("[allow-unsafe]", 1)[0], encoding="utf-8")
    project.run("sync", "--allow-effects=pure")
    before = project.snapshot(), main.read_bytes(), helper.read_bytes()
    check = project.run("check")
    audit = project.run("pkg-audit")
    if check.get("ok") is not True or audit != []:
        raise AssertionError((check, audit))
    if before != (project.snapshot(), main.read_bytes(), helper.read_bytes()):
        raise AssertionError("package audit modified inputs")
    _run(project, [qq, "run", "-t", "interp"], 9)
    if native:
        executable = folder / "verified"
        _run(project, [qq, "build", "--release", "--verify-output", "-t", "x86_64-linux", "-o", executable], 0)
        _run(project, [executable], 9)
    return {"case": "grant-free package close through a typed pointer",
            "expected": [], "actual": audit, "interpreter": 9, "verified_native": 9 if native else None,
            "exact": True}


def _helper_use(qq, folder):
    project = AuditProject(folder, qq, qq)
    entry = packages(project, True)
    entry.write_text("""import "./leaf/helper.qq" as local
import leaf/helper as dep
struct Wrap: item local.Guard
read(p *uint) uint:
 use w=Wrap{local.Guard{7}}
 if *p>0: w.item=dep.Guard{8}
 w.item.x
""", encoding="utf-8")
    project.run("sync")
    project.run("check")
    project.doc.write_text(project.doc.read_text().split("[allow-unsafe]", 1)[0], encoding="utf-8")
    # Replacing the field closes the old guard. Scope exit can close either guard.
    sites = [{"package": package, "capability": "trust",
              "required_by": [{"function": "helper.Guard.close", "file": path, "line": 7}]}
             for package, path in (("bridge", "leaf/helper.qq"), ("leaf", "helper.qq"))]
    _report(project, sites, "missing grant")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    qq = args.qq.resolve()
    with TemporaryDirectory(prefix="qq-audit-managed-close-") as directory:
        folder = Path(directory).resolve()
        rows = [_verify(qq, folder / str(i), *case, args.native) for i, case in enumerate(_CASES)]
        rows.append(_grant_free(qq, folder / "no-grants", args.native))
        _helper_use(qq, folder / "helper-use")
        rows.append(_guard_after_close(qq, folder / "guard", args.native))
    for row in rows:
        print(json.dumps(row, sort_keys=True), flush=True)
    if any(not row["exact"] for row in rows):
        raise AssertionError("wrong package audit provenance after a checked close")
    print("PASS automatic close provenance and grant-free typed pointers")


if __name__ == "__main__":
    main()
