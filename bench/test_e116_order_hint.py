#!/usr/bin/env python3
"""Check repairs for byte view ordering in both compilers."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CHAIN_HINT = "split chained byte comparisons with '&&'. For ordering, compare each 'str.cmp(a, b)' result with 0"


def check(compiler, work):
    source = work / "main.qq"
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_CACHE=str(work / "cache"))

    def run(program, *flags):
        source.write_text(program, encoding="utf-8")
        return subprocess.run([compiler, "check", "--no-cache", *flags, source.name], cwd=work,
                              env=settings, capture_output=True, text=True, timeout=30)

    cases = [(f"order(a, b str) bool: @a {op} b\n", f"to order byte views, use 'str.cmp(a, b) {op} 0'")
             for op in ("<", "<=", ">", ">=")]
    cases.append(("order(a, b, c str) bool: @a < b < c\n", CHAIN_HINT))
    for program, message in cases:
        column = program.index("@") + 1
        program = program.replace("@", "")
        for flags in ((), ("--safety-cfg-cutover",)):
            result = run(program, "--json", *flags)
            report = json.loads(result.stdout)
            expected = {"level": "error", "code": "E116", "file": source.name, "line": 1,
                        "col": column, "msg": message}
            assert result.returncode == 1 and report["ok"] is False and report["errors"] == [expected], (
                compiler, flags, program, result.stdout, result.stderr)
        result = run(program, "--compact")
        assert result.returncode == 1 and message in (result.stdout + result.stderr), (compiler, program, result)

    repair = '''import std/str
order(a, b, c str) bool: str.cmp(a, b) < 0 && str.cmp(b, c) < 0
same(a, b str) bool: a == b
different(a, b str) bool: a != b
'''
    result = run(repair, "--json")
    report = json.loads(result.stdout)
    assert result.returncode == 0 and report["ok"] is True and not report.get("errors"), (compiler, result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-order-hint-") as directory:
        for compiler in (args.qqc, args.qq):
            check(compiler.resolve(), Path(directory))
    print("PASS four relational operators, chained ordering, working repair and equality controls in both compilers")
