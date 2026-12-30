#!/usr/bin/env python3
"""Check exact active stdlib and HTTP QQ fixture cases on both compilers."""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import sys

if __package__:
    from .test_stdlib_inline import ROOT, check
else:
    from test_stdlib_inline import ROOT, check

FIXTURES = {
    "json": (
        "tests/qq/json.qq",
        (
            "json adversarial RFC 8259 rejections",
            "json cursor leaves failed advances and mismatched delimiters unconsumed",
            "json shortest finite floats and nonfinite rollback",
            "json ArrIter and ObjIter pull iteration with alloc, live views, and error checks",
            "JSON string parsing and validation agree on every single-byte escape and word tail",
            "json raw strings stop at the first flagged byte in each word",
            "json ObjIter keeps raw keys and validates the next separator at word boundaries",
            "json ObjIter scans compact key delimiters across word boundaries",
            "JSON unsigned member spans preserve numeric grammar and overflow",
            "pull reads nested values once and can retry a mismatched type",
            "pull restores unread numbers and string output on failure",
            "pull cannot complete a malformed member, delimiter or document",
            "pull shares the depth budget across typed and skipped values",
        ),
        (
            ("Stage 0 interp", "qqc", "interp", False),
            ("Stage 0 native", "qqc", "native", False),
            ("Selfhost strict interp", "qq", "interp", True),
            ("Selfhost native", "qq", "native", False),
            ("Selfhost x86_64-linux", "qq", "x86_64-linux", False),
        ),
    ),
    "http_connection": (
        "tests/qq/http_connection_token_grammar.qq",
        (
            "outbound Connection options reject malformed token lists before dialing",
        ),
        (
            ("Stage 0 native", "qqc", "native", False),
            ("Selfhost native", "qq", "native", False),
            ("Selfhost x86_64-linux", "qq", "x86_64-linux", False),
        ),
    ),
}


def run_fixture(fixture: str, cases: dict[str, tuple[str, ...]],
                runs: tuple[tuple[str, str, str, bool], ...]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target" / "release" / "qqc")
    args = parser.parse_args()
    try:
        expected = Counter((source, name) for source, names in cases.items() for name in names)
        for label, compiler_kind, target, strict in runs:
            compiler = args.qqc if compiler_kind == "qqc" else args.qq
            count = check(compiler, target, strict, tuple(cases), expected)
            print(f"PASS {fixture} {label} {count} cases", flush=True)
    except (KeyError, OSError, ValueError) as error:
        print(f"FAIL {fixture} {error}", file=sys.stderr)
        return 1
    return 0


def main(fixture: str) -> int:
    source, names, runs = FIXTURES[fixture]
    return run_fixture(fixture, {source: names}, runs)
