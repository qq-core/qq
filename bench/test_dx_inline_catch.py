#!/usr/bin/env python3
"""Check the hint for a bare return before another inline handler."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
FUNC = """f(x int) bool!badgzip|crc|bomb:
 if x==1: fail badgzip
 if x==2: fail crc
 if x==3: fail bomb
 true
"""
HINT = "wrap the preceding bare 'return' in '{ return }' before the next inline error handler"
GENERIC = "unexpected ':' in statement"
BAD = FUNC + """check(x int):
 _ = f(x) !badgzip: return !crc: return !bomb: return
other(x int):
 _ = f(x) !badgzip: return !crc|bomb: return
"""
NEGATED = """foo() bool: false
check(x, y bool) bool:
 if !x: return !y: return false
 true
other(x, y bool) bool:
 if foo() || !x: return !y: return false
 true
"""
PLAIN_CATCH = """read(x int) bool!bad:
 if x==1: fail bad
 true
check(x int,v bool) bool:
 _ = read(x) catch bad: return !v: return false
 true
"""
VALID = FUNC + """braced(x int):
 _ = f(x) !badgzip: { return } !crc: { return } !bomb: { return }
grouped(x int):
 _ = f(x) !badgzip|crc|bomb: return
branch(x int,v bool) bool:
 if f(x) !badgzip|crc|bomb: return !v: return false
 true
indented(x int,v bool) bool:
 if f(x) !badgzip|crc|bomb: return !v:
  return false
 true
value(x int,v bool) bool:
 if f(x) !badgzip|crc|bomb: return !v: false else: true
unary(x int,v bool) bool:
 _ = f(x) !badgzip: return !v !crc|bomb: return !v
 true
nested(x int,v bool) bool:
 _ = f(x) !badgzip: { _ = f(0) !badgzip|crc|bomb: return !v } !crc|bomb: return !v
 true
multiline(x int,v bool) bool:
 _ = f(x) !badgzip:
  return !v
 !crc|bomb: return !v
 true
"""
CASES = (
    ("bare_return", BAD, [(7, 28, HINT), (9, 28, HINT)]),
    ("negated_conditions", NEGATED, [(3, 18, GENERIC), (6, 27, GENERIC)]),
    ("plain_catch", PLAIN_CATCH, [(5, 34, GENERIC)]),
    ("valid", VALID, []),
)


def check(compilers, folder):
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1", QQ_CACHE=str(folder / "cache"))
    for name, source, expected in CASES:
        file = name + ".qq"
        path = folder / file
        path.write_text(source, encoding="utf-8")
        outputs = []
        for tool in compilers:
            command = [str(tool), "check", "--json", "--no-cache"]
            proc = subprocess.run([*command, file], cwd=folder, env=settings,
                                  capture_output=True, text=True, timeout=30)
            report = json.loads(proc.stdout)
            assert (proc.returncode, report["ok"]) == (int(bool(expected)), not expected), (tool, name, proc)
            errors = report.get("errors", [])
            assert all(row["code"] == "E010" and row["file"] == file for row in errors), (tool, name, errors)
            rows = [(row["line"], row["col"], row["msg"]) for row in errors]
            assert rows == expected, (tool, name, rows, expected)
            outputs.append(proc.stdout)
            if name == "bare_return":
                fix = subprocess.run([*command, "--fix", "--dry-run", file], cwd=folder, env=settings,
                                     capture_output=True, text=True, timeout=30)
                assert fix.returncode == 1 and not json.loads(fix.stdout).get("edits"), (tool, fix)
                assert path.read_text(encoding="utf-8") == source, (tool, path)
        assert outputs[0] == outputs[1], (name, outputs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-inline-catch-") as directory:
        check((args.qqc.resolve(), args.qq.resolve()), Path(directory))
    print("PASS two inline-handler hints, three unchanged errors and eight accepted forms in both compilers")
