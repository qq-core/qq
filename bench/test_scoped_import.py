#!/usr/bin/env python3
"""Diagnose local imports and keep errors in the following statement or arm."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from test_parser_hints import ROOT, diagnostic_signature, run

MOVE = "move this import to module scope"
TYPED = "omit ':' in a local, as in 'i uint = 2'. File constants can use 'const LIMIT uint = 8'"
EMPTY = "expected an expression inside '()'"
CATCH_ALL = "use '_' for the catch-all match arm"
OWNED_FN = "Remove '->' and its type. To specify the result type, use a binding of type 'OwnedFn(...) T'"
TRIAL = 'test "local import":\n import std/str\n assert(str.len("a") == 1)\n'
UNCLOSED_GROUP = ('pair(a,b uint) uint: a+b\nmain() {\n'
                  ' _=pair(if true: 17 else: import std/str: {eq, ())\n bad:uint=7\n}\n')
CASES = (
    (TRIAL, [("E010", 2, 2, MOVE)]),
    ('test "body" { import std/str: {eq}; value:uint=7; _=value }\n',
     [("E010", 1, 15, MOVE), ("E010", 1, 42, TYPED)]),
    ('main():\n if false: import std/str else: value:uint=7\n',
     [("E010", 2, 12, MOVE), ("E010", 2, 38, TYPED)]),
    ('read(value uint) uint: value\nmain():\n _=read(if true: 17 else: import std/str)\n',
     [("E010", 3, 27, MOVE)]),
    ('pair(a, b uint) uint: a + b\nmain():\n _=pair(if true: 17 else: import std/str ())\n',
     [("E010", 3, 27, MOVE), ("E010", 3, 42, EMPTY)]),
    ('pair(a,b uint) uint: a+b\nmain() {\n'
     ' _=pair(if true: 17 else: import std/str: {eq, len}, ())\n bad:uint=7\n}\n',
     [("E010", 3, 27, MOVE), ("E010", 3, 54, EMPTY), ("E010", 4, 5, TYPED)]),
    ('main():\n data=[1,2]\n _=data[if true: 0 else: import std/str]\n',
     [("E010", 3, 26, MOVE)]),
    ('read() uint !missing|bad: fail missing\nprobe() uint:\n read() !missing: import std/str !bad: bad:uint=7\n',
     [("E010", 3, 19, MOVE), ("E010", 3, 43, TYPED)]),
    ('consume(f fn()) { f() }\nmain():\n consume(|| {\n  import std/str\n  value:uint=7\n  _=value\n })\n',
     [("E010", 4, 3, MOVE), ("E010", 5, 8, TYPED)]),
    ('main():\n match true { true => import std/str, else => _=2 }\n',
     [("E010", 2, 23, MOVE), ("E011", 2, 39, CATCH_ALL)]),
    ('main():\n match true { true => import std/str: eq, len, else => _=2 }\n',
     [("E010", 2, 23, MOVE), ("E011", 2, 48, CATCH_ALL)]),
    ('read(n uint, f OwnedFn() uint) uint uses alloc: n+f()\nmain() uint uses alloc:\n'
     ' return read(if true: 17 else: import std/str: eq, move\n  || -> uint: 0)\n',
     [("E010", 3, 32, MOVE), ("E010", 4, 6, OWNED_FN)]),
    ('call(f fn()): f()\nmain():\n call(|| {\n  match true { true => import std/str: eq, _\n'
     '   => bad:uint=7 }\n })\n', [("E010", 4, 24, MOVE), ("E010", 5, 10, TYPED)]),
    ('call(f fn()): f()\nmain():\n call(|| {\n  import std/str: eq, len\n  bad:uint=7\n })\n',
     [("E010", 4, 3, MOVE), ("E010", 5, 6, TYPED)]),
    ('main():\n match true { true => import std/str false => bad:uint=7 }\n',
     [("E010", 2, 23, MOVE), ("E010", 2, 50, TYPED)]),
    ('enum Choice: Left Right\nmain():\n while false {\n  match Choice.Left { .Left => import std/str .Right => bad:uint=7 }\n }\n',
     [("E010", 4, 32, MOVE), ("E010", 4, 60, TYPED)]),
    ('enum Choice: Left Right\nmain():\n while false {\n  match Choice.Left { .Left => import "demo.qq" .Right => bad:uint=7 }\n }\n',
     [("E010", 4, 32, MOVE), ("E010", 4, 62, TYPED)]),
    ('import std/str\ntest "body":\n assert(str.eq("a", "a"))\n', []),
)


def check(compilers, source, text, expected, *, exact=True):
    source.write_text(text, encoding="utf-8")
    for exe in compilers:
        for flags in ((), ("--safety-cfg-cutover",)):
            rc, row = run(exe, source, "--no-cache", *flags)
            signature = diagnostic_signature(row)
            if not exact:
                signature = [diag for diag in signature if diag[3] in (MOVE, EMPTY)]
            if (rc, row["ok"], signature) != (int(bool(expected)), not expected, expected):
                raise AssertionError((exe, flags, text, rc, row))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    compilers = args.qqc.resolve(), args.qq.resolve()
    with TemporaryDirectory(prefix="qq-scoped-import-") as directory:
        source = Path(directory) / "main.qq"
        for text, expected in CASES:
            check(compilers, source, text, expected)
        # The missing group brace must leave the empty call argument visible.
        check(compilers, source, UNCLOSED_GROUP, [("E010", 3, 27, MOVE), ("E010", 3, 48, EMPTY)], exact=False)
    print(f"PASS {4 * (len(CASES) + 1)} scoped import diagnostic checks")


if __name__ == "__main__":
    main()
