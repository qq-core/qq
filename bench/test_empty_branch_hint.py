#!/usr/bin/env python3
"""Check the missing-body hint for statement branches in both compilers."""

import argparse
from pathlib import Path
import tempfile

from test_parser_hints import ROOT, diagnostic_signature, run

HINT = "expected indented block. If no value is required, replace ':' with '{}'"
BRACED_HINT = "indented ':' blocks are not allowed inside '{ ... }'. Use '{ ... }' for the branch body"
HEAD = "choose(opt ?uint) uint:\n"
TAIL = " 1\n"
BRANCHES = (
    (" if _=opt@\n else: return 0\n", 3),
    (" if _=opt@\n elif true: return 0\n", 3),
    (" if _=opt: return 1\n elif true@\n else: return 0\n", 4),
)
VALUE = """choose(ok bool) uint:
 out=if ok:
 else: 0
 out
"""
HANDLER = """read() uint!bad: fail bad
choose(ok bool) uint:
 @OPEN@read() !bad: {
@BODY@
  0
 }@CLOSE@
"""
INDENTED = """  if ok:
   return 7
  else:
   return 9"""
BRACED = """  if ok {
   return 7
  } else {
   return 9
  }"""

CALLBACK = """call(f Fn(int) int) int: f(1)
probe() int: call(|n| {
 if n < 0:
  return -1
 if n > 0:
  return 1
 0
})
"""


def check_braced_callback(compiler: Path, source: Path):
    source.write_text(CALLBACK, encoding="utf-8")
    rc, row = run(compiler, source)
    expected = [("E010", 3, 10, BRACED_HINT), ("E010", 5, 10, BRACED_HINT)]
    if rc != 1 or diagnostic_signature(row) != expected:
        raise AssertionError((compiler, row))
    source.write_text(CALLBACK.replace(":\n  return -1", " { return -1 }").replace(
        ":\n  return 1", ": return 1"), encoding="utf-8")
    rc, row = run(compiler, source)
    if rc != 0 or not row["ok"]:
        raise AssertionError((compiler, row))


def check_braced_handler(compiler: Path, source: Path):
    for opening, closing, code in (("", "", "E016"), ("(", ")", "E010")):
        body = HANDLER.replace("@OPEN@", opening).replace("@CLOSE@", closing)
        source.write_text(body.replace("@BODY@", INDENTED), encoding="utf-8")
        rc, row = run(compiler, source)
        if rc != 1 or diagnostic_signature(row)[:1] != [(code, 4, 8, BRACED_HINT)]:
            raise AssertionError((compiler, row))
        source.write_text(body.replace("@BODY@", BRACED), encoding="utf-8")
        rc, row = run(compiler, source)
        if rc != 0 or not row["ok"]:
            raise AssertionError((compiler, row))


def check_untyped_empty_branch(compiler: Path, source: Path):
    hint = "empty '{}' is a record literal here. Put a single '{}' directly after the condition or 'else'"
    else_branch = (" if _=opt: return 2\n else@\n", 4)
    generic = "struct literal requires a struct type"
    controls = (
        (HEAD + " if _=opt { {} }\n" + TAIL, 2, 13, hint),
        (HEAD + " if _=opt:\n  ({})\n" + TAIL, 3, 4, hint),
        (HEAD + " {}\n" + TAIL, 2, 2, generic),
        (HEAD + " if _=opt:\n  {}\n  return 0\n" + TAIL, 3, 3, generic),
        ("choose(ok bool) uint:\n out=if ok:\n  {}\n else: 1\n out\n", 3, 3, generic),
    )
    for flags in ((), ("--safety-cfg-cutover",)):
        for branch, line in (*BRANCHES, else_branch):
            body = HEAD + branch + TAIL
            source.write_text(body.replace("@", ":\n  {}"), encoding="utf-8")
            rc, row = run(compiler, source, *flags)
            if rc != 1 or diagnostic_signature(row) != [("E116", line, 3, hint)]:
                raise AssertionError((compiler, branch, flags, row))
            source.write_text(body.replace("@", " {}"), encoding="utf-8")
            rc, row = run(compiler, source, *flags)
            if rc != 0 or not row["ok"]:
                raise AssertionError((compiler, branch, flags, row))

        for body, line, col, msg in controls:
            source.write_text(body, encoding="utf-8")
            rc, row = run(compiler, source, *flags)
            if rc != 1 or diagnostic_signature(row) != [("E116", line, col, msg)]:
                raise AssertionError((compiler, body, flags, row))

        source.write_text("struct R: n uint\nselect(b bool) R:\n if b:\n  {}\n else: R{1}\n", encoding="utf-8")
        rc, row = run(compiler, source, *flags)
        if rc != 0 or not row["ok"]:
            raise AssertionError((compiler, flags, row))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-empty-branch-") as tmp:
        source = Path(tmp) / "main.qq"
        for compiler in (args.qqc.resolve(), args.qq.resolve()):
            for branch, line in BRANCHES:
                body = HEAD + branch + TAIL
                source.write_text(body.replace("@", ": // Empty branch"), encoding="utf-8")
                rc, row = run(compiler, source)
                if rc != 1 or diagnostic_signature(row) != [("E016", line, 2, HINT)]:
                    raise AssertionError((compiler, branch, row))
                source.write_text(body.replace("@", " {}"), encoding="utf-8")
                rc, row = run(compiler, source)
                if rc != 0 or not row["ok"]:
                    raise AssertionError((compiler, branch, row))
            source.write_text(VALUE, encoding="utf-8")
            rc, row = run(compiler, source)
            if rc != 1 or diagnostic_signature(row) != [("E016", 3, 2, "expected indented block")]:
                raise AssertionError((compiler, row))
            check_braced_callback(compiler, source)
            check_braced_handler(compiler, source)
            check_untyped_empty_branch(compiler, source)
    print("Missing and indented statement branch diagnostics and repairs agree")


if __name__ == "__main__":
    main()
