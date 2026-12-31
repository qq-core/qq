#!/usr/bin/env python3
"""Check which package effects can reach checked error handlers."""

import argparse
from pathlib import Path
import tempfile

from pkg_audit_fixture import AuditProject
from test_pkg_audit import _expect, _report
from test_pkg_audit_routes import ROOT, _RECEIVER_IMPORTS, packages

ENTRY = """exercise(input *uint) uint uses mem:
 _=a.safe(input)+b.safe(input)+c.safe(input)
 """
MAIN = "\nmain() uint uses mem:\n n=9\n exercise(&n)\n"
TAGS = "type Failure=first|second\n"
PICK = TAGS + """pick(dst *a.R,flag *uint) uint!Failure:
 if *flag==9:
  *dst=c.R{3}
  fail first
 *dst=b.R{2}
 fail second
"""
THREE = """type Failure=first|second|third
pick(dst *a.R,input *uint) uint!Failure:
 if *input==9:
  *dst=b.R{2}
  fail first
 if *input==8:
  *dst=c.R{3}
  fail second
 *dst=a.R{1}
 fail third
"""
CASES = (
    ("A partial handler keeps its own deferred write out of the residual path", PICK, """r=a.R{1}
 v=(pick(&r,input) catch {first: {defer r=c.R{4}; 11}}) catch {
  second: r.read(input)+r.x
  _: a.make().read(input)
 }
 v+r.x""", "b"),
    ("Forwarding runs cleanup with only the residual error state", TAGS + """pick(dst *a.R,flag *uint) uint!Failure:
 if *flag==9:
  *dst=a.R{2}
  fail first
 *dst=c.R{3}
 fail second
relay(dst,done *a.R,flag *uint) uint!second:
 defer {*done=b.R{7}}
 pick(dst,flag) !first: {defer *dst=a.R{6}; 13}
""", """r=a.R{1}
 s=a.R{2}
 v=relay(&r,&s,input) catch {second: r.read(input)+r.x+s.read(input)+s.x}
 v+r.x+s.x""", "bc"),
    ("A grouped handler joins only the tags it handles", THREE, """r=a.R{0}
 pick(&r,input) catch {first|second: r.read(input)+r.x, _: 0}""", "bc"),
    ("The same tag retains writes from both paths", TAGS + """pick(dst *a.R,flag *uint) uint!Failure:
 if *flag==9:
  *dst=b.R{2}
  fail first
 *dst=c.R{3}
 fail first
""", """r=a.R{0}
 pick(&r,input) catch {first: r.read(input), second: a.make().read(input)}""", "bc"),
    ("A fallback sees only cases unhandled by named arms", THREE, """r=a.R{0}
 pick(&r,input) catch {first: 0, second: 0, _: r.read(input)+r.x}""", "a"),
    ("Forwarded payload errors keep the state of their tag", """type Failure=first(uint)|second(uint)
pick(dst *a.R,flag *uint) uint!Failure:
 if *flag==9:
  *dst=b.R{2}
  fail first(17)
 *dst=c.R{3}
 fail second(23)
relay(dst *a.R,flag *uint) uint!Failure: pick(dst,flag)?
""", """r=a.R{1}
 relay(&r,input) catch {first(n): r.read(input)+r.x+n, second(n): n}""", "b"),
    ("A cached failure keeps the current caller's state", "once() uint!first: fail first\n", """r=a.R{1}
 _=once() catch {first: 0}
 r=b.R{2}
 once() catch {first: r.read(input), _: c.make().read(input)}""", "b"),
    ("A guard failure carries its tag into the caller", TAGS + """guard(dst *a.R,flag *uint) uint!Failure:
 *dst=b.R{2}
 *flag!=9 else fail first
 *dst=c.R{3}
 fail second
""", """r=a.R{0}
 guard(&r,input) catch {first: r.read(input), _: 0}""", "b"),
    ("A library call carries checked tags across a partial catch", "import std/toml\n", """r=b.R{2}
 text=if *input==9: "invalid" else: "a = 1"
 limit=if *input==9: 20 else: 1
 doc=(toml.parse(text,max_bytes=limit) catch {badtoml: return r.read(input)+r.x}) catch {
  limit: return c.make().read(input)+20
  _: return a.make().read(input)+40
 }
 doc.close()
 0""", "bc"),
)
MOUNTS = (("a", "bridge", "leaf/helper.qq"), ("b", "leaf", "helper.qq"), ("c", "outer", "bridge/leaf/helper.qq"))


def exact(project, label, routes):
    result = project.run("check")
    if result.get("ok") is not True:
        raise AssertionError((label, result))
    actual = project.run("pkg-audit")
    expected = [{"package": package, "capability": "mem",
                 "required_by": [{"function": "helper.R.read", "file": path, "line": 4}]}
                for alias, package, path in MOUNTS if alias in routes]
    if actual != expected:
        raise AssertionError((label, actual, expected))


def verify(project):
    main = packages(project, False)
    problems = []
    for i, (label, declaration, body, routes) in enumerate(CASES):
        source = _RECEIVER_IMPORTS + declaration + ENTRY + body + MAIN
        if "import std/toml" in declaration:
            source = source.replace("uses mem:", "uses mem alloc:")
        main.write_text(source, encoding="utf-8")
        if i == 0:
            project.run("sync")
        try:
            exact(project, label, routes)
        except AssertionError as exc:
            problems.append(exc.args)
    if problems:
        raise AssertionError(problems)


def single_package(project):
    # A call can end all paths to the next statement even with just one mount.
    project.package("calc", """type Problem=first|second
_attempt(n uint) uint!Problem:
 if n==0: fail first
 trust { n }
_done() uint!Problem: 7
_stop() uint!Problem: fail second
_relay() uint!Problem:
 defer { _=trust { 8 } }
 _=_stop()?
 trust { 9 }
run(n uint) uint:
 a=_attempt(n) catch {
  first: trust { 1 }
  second: trust { 2 }
 }
 b=_done() catch {_: trust { 3 }}
 c=_relay() catch {
  first: trust { 4 }
  second: trust { 5 }
 }
 a+b+c
one() uint!first: fail first
live() uint: trust { 6 }
other() uint: trust { 7 }
""")
    # At the walk limit a deferred call can only fail with a declared tag.
    client = """import calc
deep() uint:
 (calc.one() catch {first: calc.live(), _: calc.other()})""" + "+1" * 254
    (project.src / "main.qq").write_text(client + "\nmain() uint: calc.run(3)+deep()\n")
    project.doc.write_text('name="client"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\ncalc=["trust"]\n')
    project.run("sync")
    project.run("check")
    expected = _expect("calc", "trust", (4, "_attempt"), (8, "_relay"), (13, "run"), (19, "run"), (23, "live"))
    _report(project, [expected], "granted")


def audit_without_grants(project):
    main = packages(project, False)
    main.write_text("""import std/str
import leaf/helper as b
main() uint uses mem:
 n=9
 str.parse_u64("invalid") catch {badint: b.safe(&n), _: b.make().read(&n)}
""", encoding="utf-8")
    project.run("sync")
    doc = project.doc.read_text(encoding="utf-8").split("[allow-unsafe]", 1)[0]
    project.doc.write_text(doc, encoding="utf-8")
    before = project.snapshot()
    rows = project.run("pkg-audit")
    if rows != [] or project.snapshot() != before:
        raise AssertionError(("audit of an unreachable handler without grants", rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    qq = parser.parse_args().qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq-audit-failure-") as folder:
        base = Path(folder)
        verify(AuditProject(base / "routes", qq, qq))
        single_package(AuditProject(base / "single", qq, qq))
        audit_without_grants(AuditProject(base / "ungranted", qq, qq))
    print("PASS package audit error tags, caller state, and deferred propagation")
