#!/usr/bin/env python3
"""Check that error contract diagnostics follow the same order in both frontends."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def diagnostic(code, col, msg):
    return {"level": "error", "code": code, "file": "main.qq", "line": 2, "col": col, "msg": msg}


def missing_type(col):
    return diagnostic("E102", col, "unknown type 'Missing'")


def missing_alias(col):
    return diagnostic("E108", col, "module 'dep' has no error alias 'Nope'")


CASES = (
    (
        "add and subtract the same alias",
        "f() uint!bad(Missing)|dep.Nope-dep.Nope: 0",
        [missing_type(10), missing_alias(1)],
    ),
    (
        "alias first",
        "f() uint!dep.Nope|bad(Missing): 0",
        [missing_alias(1), missing_type(19)],
    ),
    (
        "callback subtraction",
        "f(cb fn() uint!bad(Missing)-dep.Nope): _=cb",
        [missing_type(16), missing_alias(3)],
    ),
    (
        "bare contract",
        "f() uint!dep.Nope-dep.Nope: 0",
        [missing_alias(1)],
    ),
    (
        "bare callback with no resolvable tag",
        "f(cb fn() uint!dep.Nope): _=cb",
        [missing_alias(3), diagnostic("E116", 3, "fallible callback requires a resolved, nonempty set of error tags")],
    ),
    (
        "alias declaration graph",
        "type Mix=bad(Missing)|dep.Nope",
        [missing_alias(1), missing_type(10)],
    ),
    (
        "shared generic declaration",
        "f<T>(x T) T!bad(T)|dep.Nope: x\nmain():\n _=f(1) catch {bad: 0}\n _=f(true) catch {bad: false}",
        [missing_alias(1)],
    ),
    (
        "valid addition and subtraction",
        "f() uint!dep.Read|other(uint)-missing: fail other(7)",
        [],
    ),
)


def check(exe, root, settings, label, errors):
    result = subprocess.run(
        [exe, "check", "--no-cache", "--json", "main.qq"],
        cwd=root,
        env=settings,
        check=False,
        text=True,
        capture_output=True,
        timeout=20,
    )
    status = 1 if errors else 0
    expected = {"ok": not errors}
    if errors:
        expected["errors"] = errors
    if result.returncode != status or result.stderr or json.loads(result.stdout) != expected:
        raise AssertionError((exe, label, expected, result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    compilers = args.qqc.resolve(), args.qq.resolve()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq_err_contract_order_") as work:
        root = Path(work)
        (root / "dep.qq").write_text("type Read=missing\n", encoding="utf-8")
        for label, source, errors in CASES:
            (root / "main.qq").write_text(f"import dep\n{source}\n", encoding="utf-8")
            for exe in compilers:
                check(exe, root, settings, label, errors)
    print(f"error contract diagnostic order agrees on {len(CASES)} cases")


if __name__ == "__main__":
    main()
