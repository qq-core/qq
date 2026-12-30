#!/usr/bin/env python3
"""Check package effect provenance through checked enum payloads."""

import argparse
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from pkg_audit_fixture import AuditProject
from test_pkg_audit_routes import HELPER, ROOT, _RECEIVER_IMPORTS, packages

ENTRY = """main() uint uses mem:
 n=9
 p=&n
 _=a.safe(p)+b.safe(p)+c.safe(p)
 """
CASES = (
    ("named slots retain the value evaluated for each written operand", """enum Choice: both(left a.R,right a.R),empty
replace(dst *a.R,val a.R) a.R:
 old=*dst
 *dst=val
 old
""", """item=b.R{7}
 v=Choice.both(right=replace(&item,c.R{8}),left=replace(&item,a.R{1}))
 match v {both(left,right) {
  if left.x!=8||right.x!=7 { return 1 }
  right.read(p)
 },empty: 0}""", "b"),
    ("the joined result retains both payloads of the same tag", """enum Choice: one(a.R),empty
choose(p *uint) Choice:
 if *p==9: return Choice.one(b.make())
 Choice.one(c.make())
""", "match choose(p) {one(r): r.read(p),empty: 0}", "bc"),
    ("alternative bindings use their own payload positions", """enum Choice: left(a.R,a.R),right(a.R,a.R)
choose(p *uint) Choice:
 if *p==9: return Choice.left(a.make(),b.make())
 Choice.right(c.make(),a.make())
""", "match choose(p) {left(_,r) | right(r,_): r.read(p)}", "bc"),
    ("a pointer scrutinee supplies its checked payload", "enum Choice: one(a.R),empty\n",
     "v=Choice.one(b.make())\n q=&v\n match q {one(r): r.read(p),empty: 0}", "b"),
    ("a known tag excludes the separate arm's effect", "enum Choice: one(a.R),other(a.R)\n",
     "v=Choice.one(b.make())\n match v {one(r): r.read(p),other(r): c.make().read(p)}", "b"),
    ("nested payloads preserve their own discriminants", """enum Choice: one(a.R),other(a.R)
enum Stage: active(Choice),idle
choose(p *uint) Stage:
 if *p==9: return Stage.active(Choice.one(b.make()))
 Stage.active(Choice.other(c.make()))
""", "match choose(p) {active(v): match v {one(r): r.read(p),other(r): r.x+8},idle: 0}", "b"),
    ("a bound pointer can update a caller slot", "enum Choice: one(*a.R),empty\n",
     "item=a.make()\n v=Choice.one(&item)\n match v {one(q) {*q=b.make()},empty {}}\n item.read(p)", "b"),
)
MOUNTS = (("a", "bridge", "leaf/helper.qq"), ("b", "leaf", "helper.qq"), ("c", "outer", "bridge/leaf/helper.qq"))
CLEANUP = "enum Choice: one(a.Token),empty\n"
TOKEN = "struct Token: p *uint\nToken.close() uses mem: _=p[0]\n"
TOKEN_BODY = "v=Choice.one(b.Token{p})\n "
SINGLE = """import leaf/helper as b
enum Choice: one(b.R),empty
main() uint uses mem:
 n=9
 p=&n
 match Choice.empty {empty: b.safe(p),one(r): r.read(p)}
"""


def rows(routes, function, line):
    return [{"package": package, "capability": "mem",
             "required_by": [{"function": function, "file": file, "line": line}]}
            for alias, package, file in MOUNTS if alias in routes]


def verify(qq: Path, native: bool) -> None:
    problems = []

    def check(project, main, name, expected):
        result = project.run("check")
        if result.get("ok") is not True:
            raise AssertionError((name, result))

        def run(*args):
            return subprocess.run(args, cwd=project.app, env=project.config, capture_output=True, text=True, timeout=30)

        runs = [run(qq, "run", "-t", "interp")]
        if native:
            binary = project.base / "verified"
            build = run(qq, "build", "--release", "--verify-output", "-t", "x86_64-linux", "-o", binary)
            if build.returncode != 0:
                raise AssertionError((name, build))
            runs.append(run(binary))
        for result in runs:
            if (result.returncode, result.stdout, result.stderr) != (9, "", ""):
                raise AssertionError((name, result))

        inputs = project.snapshot(), main.read_bytes()
        actual = project.run("pkg-audit")
        if actual != expected:
            problems.append((name, actual, expected))
        if inputs != (project.snapshot(), main.read_bytes()):
            raise AssertionError((name, "audit changed package inputs"))

    with TemporaryDirectory(prefix="qq-pkg-audit-match-") as directory:
        project = AuditProject(Path(directory), qq, qq)
        main = packages(project, False)
        for i, (name, decl, body, routes) in enumerate(CASES):
            main.write_text(_RECEIVER_IMPORTS + decl + ENTRY + body + "\n", encoding="utf-8")
            if i == 0:
                project.run("sync")
            check(project, main, name, rows(routes, "helper.R.read", 4))

    with TemporaryDirectory(prefix="qq-pkg-audit-match-cleanup-") as directory:
        project = AuditProject(Path(directory), qq, qq)
        main = packages(project, False)
        (project.base / "outer/bridge/leaf/helper.qq").write_text(HELPER + TOKEN, encoding="utf-8")
        for i, (name, body) in enumerate((
            ("the enum closes its constructed payload", "_=v"),
            ("an ignored payload closes under its own route", "match v {one(_) {},empty {}}"),
            ("a bound payload keeps its route until cleanup", "match v {one(t) {_=t.p},empty {}}"),
        )):
            main.write_text(_RECEIVER_IMPORTS + CLEANUP + ENTRY + TOKEN_BODY + body + "\n n\n", encoding="utf-8")
            if i == 0:
                project.run("sync")
            check(project, main, name, rows("b", "helper.Token.close", 10))

    with TemporaryDirectory(prefix="qq-pkg-audit-match-single-") as directory:
        project = AuditProject(Path(directory), qq, qq)
        main = packages(project, False)
        project.doc.write_text('name="app"\n[deps]\nleaf={path="../outer/bridge/leaf"}\n[allow-unsafe]\nleaf=["all"]\n')
        main.write_text(SINGLE, encoding="utf-8")
        project.run("sync")
        check(project, main, "inline constructor with a single package mount", [])

    if problems:
        raise AssertionError(problems)
    print(f"PASS {len(CASES)} checked match payload routes, 3 cleanup routes and 1 single-mount control")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    verify(args.qq.resolve(), args.native)
