#!/usr/bin/env python3
"""Trace caught payloads and the caller state that reaches each handler."""

import argparse
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from pkg_audit_fixture import AuditProject
from test_pkg_audit_failure_paths import ENTRY, MAIN, exact
from test_pkg_audit_routes import HELPER, ROOT, _RECEIVER_IMPORTS, check_rows, packages

RECORD = "struct Wrap: item a.R\n"
TWO = """type Failure=bad(a.R)|other(a.R)
raise(input *uint) uint!Failure:
 if *input==9: fail bad(b.make())
 fail other(c.make())
"""
CASES = (
    ("propagated payload", """type Failure=bad(a.R)
issue() uint!Failure: fail bad(b.make())
relay() uint!Failure: issue()?
""", "relay() catch {bad(r): Wrap{r}.item.read(input)}", "b"),
    ("the partial catch forwards only its residual payload", TWO,
     "(raise(input) catch {other(r): r.x+8}) catch {bad(r): Wrap{r}.item.read(input)}", "b"),
    ("one handler joins payloads of the same tag", """type Failure=bad(a.R)|other(a.R)
issue(input *uint) uint!Failure:
 if *input==9: fail bad(b.make())
 if *input==8: fail bad(c.make())
 fail other(a.make())
""", "issue(input) catch {bad(r): Wrap{r}.item.read(input), other(r): 0}", "bc"),
    ("one handler joins only the tags it handles", """type Failure=bad(a.R)|other(a.R)|last(a.R)
issue(input *uint) uint!Failure:
 if *input==9: fail bad(b.make())
 if *input==8: fail other(c.make())
 fail last(a.make())
""", "issue(input) catch {bad(r)|other(r): Wrap{r}.item.read(input), last(r): 0}", "bc"),
    ("copy payload before deferred writes", """type Failure=bad(a.R)
issue() uint!Failure:
 r=b.R{7}
 defer {r=c.R{8}}
 fail bad(r)
""", "issue() catch {bad(r) { if r.x!=7: return 1; Wrap{r}.item.read(input) }}", "b"),
    ("payload and caller state share the failure edge", """type Failure=bad(a.R)
issue(dst *a.R,value a.R) uint!Failure:
 old=*dst
 *dst=value
 fail bad(old)
""", """item=b.R{7}
 issue(&item,c.R{8}) catch {bad(r) {
  if r.x!=7||item.x!=8: return 1
  _=Wrap{r}.item.read(input)
  Wrap{item}.item.read(input)
 }}""", "bc"),
    ("cached failure keeps its payload and uses the current caller state", """type Failure=bad(a.R)
issue() uint!Failure: fail bad(b.R{7})
""", """item=a.R{1}
 _=issue() catch {bad(r): r.x}
 item=c.R{8}
 issue() catch {bad(r) {
  if r.x!=7||item.x!=8: return 1
  _=Wrap{r}.item.read(input)
  Wrap{item}.item.read(input)
 }}""", "bc"),
    ("guard failure carries its payload", """type Failure=bad(a.R)
issue(input *uint) uint!Failure:
 *input!=9 else fail bad(b.make())
 9
""", "issue(input) catch {bad(r): Wrap{r}.item.read(input)}", "b"),
)

OWNER = """struct Token: n uint
Token.close() uses mem:
 x=n
 p=&x
 _=p[0]
"""
OWNING = (
    ("transfer the owner to a bound handler", "bad(t): t.n", "bad(tok)", ("leaf",)),
    ("discard the owner in a named handler", "bad: 9", "bad(tok)", ("leaf",)),
    ("discard the owner in a wildcard handler", "_: 9", "bad(tok)", ("leaf",)),
    ("a bare tag carries no owner to discard", "_: 9", "plain", ()),
)


def run(project, *command, expected):
    result = subprocess.run(command, cwd=project.app, env=project.config, capture_output=True, text=True, timeout=30)
    if result.returncode != expected or result.stderr:
        raise AssertionError((command, result))


def execute(project, compiler):
    run(project, compiler, "run", "-t", "interp", expected=9)
    out = project.base / "verified"
    run(project, compiler, "build", "--release", "--verify-output", "-t", "x86_64-linux", "-o", out, expected=0)
    run(project, out, expected=9)


def verify(compiler, base, case, native):
    label, declarations, body, aliases = case
    project = AuditProject(base, compiler, compiler)
    source = packages(project, False)
    source.write_text(_RECEIVER_IMPORTS + RECORD + declarations + ENTRY + body + MAIN, encoding="utf-8")
    project.run("sync")
    project.run("check")
    if native:
        execute(project, compiler)
    before = project.snapshot(), source.read_bytes()
    try:
        exact(project, label, aliases)
    finally:
        if before != (project.snapshot(), source.read_bytes()):
            raise AssertionError((label, "audit changed the package inputs"))


def verify_owner(compiler, base, case, native):
    label, arm, failure, expected = case
    project = AuditProject(base, compiler, compiler)
    source = packages(project, False)
    helper = base / "outer/bridge/leaf/helper.qq"
    helper.write_text(HELPER + OWNER, encoding="utf-8")
    tags = "bad(a.Token)|plain" if failure == "plain" else "bad(a.Token)"
    owner = "" if failure == "plain" else " tok=b.Token{9}\n"
    decl = f"type Failure={tags}\nissue() uint!Failure:\n{owner} fail {failure}\n"
    source.write_text(_RECEIVER_IMPORTS + decl + ENTRY + f"issue() catch {{{arm}}}" + MAIN, encoding="utf-8")
    project.run("sync")
    project.run("check")
    if native:
        execute(project, compiler)
    check_rows(project, [(key, "mem", "helper.qq", 13, "helper.Token.close") for key in expected], label)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    problems = []
    with TemporaryDirectory(prefix="qq-audit-payload-") as folder:
        cases = [(verify, case) for case in CASES] + [(verify_owner, case) for case in OWNING]
        for i, (verify_case, case) in enumerate(cases):
            try:
                verify_case(args.qq.resolve(), Path(folder) / str(i), case, args.native)
            except AssertionError as error:
                problems.append(error.args)
            else:
                print("PASS " + case[0], flush=True)
    if problems:
        raise AssertionError(problems)


if __name__ == "__main__":
    main()
