#!/usr/bin/env python3
"""Check the missing-body hint for statement branches in both compilers."""

import argparse
from pathlib import Path
import tempfile

from test_parser_hints import ROOT, diagnostic_signature, run

HINT = "expected indented block. If no value is required, replace ':' with '{}'"
BRACED_HINT = ("expected indented block (indented ':' blocks are not allowed inside '{ ... }'). "
               "Write 'if condition { ... } else { ... }'.")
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


def check_braced_handler(compiler: Path, source: Path):
    for opening, closing, code in (("", "", "E016"), ("(", ")", "E010")):
        body = HANDLER.replace("@OPEN@", opening).replace("@CLOSE@", closing)
        source.write_text(body.replace("@BODY@", INDENTED), encoding="utf-8")
        rc, row = run(compiler, source)
        assert rc == 1 and diagnostic_signature(row)[0] == (
            code, 4, 8, BRACED_HINT
        ), (compiler, row)
        source.write_text(body.replace("@BODY@", BRACED), encoding="utf-8")
        rc, row = run(compiler, source)
        assert rc == 0 and row["ok"], (compiler, row)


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
                assert rc == 1 and diagnostic_signature(row) == [
                    ("E016", line, 2, HINT)
                ], (compiler, branch, row)
                source.write_text(body.replace("@", " {}"), encoding="utf-8")
                rc, row = run(compiler, source)
                assert rc == 0 and row["ok"], (compiler, branch, row)
            source.write_text(VALUE, encoding="utf-8")
            rc, row = run(compiler, source)
            assert rc == 1 and diagnostic_signature(row) == [
                ("E016", 3, 2, "expected indented block")
            ], (compiler, row)
            check_braced_handler(compiler, source)
    print("Missing and indented statement branch diagnostics and repairs agree")


if __name__ == "__main__":
    main()
