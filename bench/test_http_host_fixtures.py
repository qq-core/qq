#!/usr/bin/env python3
"""Check HTTP Host and Connection parsing fixtures across compiler generations."""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import sys

if __package__:
    from .test_stdlib_inline import ROOT, check
else:
    from test_stdlib_inline import ROOT, check

SOURCE = "tests/qq/http_host.qq"
EXPECTED = Counter((SOURCE, name) for name in (
    "HTTP rejects malformed Host inbound and on both outbound paths",
    "HTTP accepts valid Host authority values",
    "HTTP persistence respects repeated Connection fields and complete options",
    "malformed Connection options prevent connection reuse",
))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target" / "release" / "qqc")
    args = parser.parse_args()
    runs = ((args.qqc, "native", False, "Stage 0 native"),
            (args.qq, "native", False, "Selfhost native"),
            (args.qq, "x86_64-linux", False, "Selfhost x86-64"))
    for compiler, target, strict, label in runs:
        count = check(compiler, target, strict, (SOURCE,), EXPECTED, timeout=90)
        print(f"PASS {label} {count} HTTP Host tests", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as error:
        print(f"FAIL {error}", file=sys.stderr)
        raise SystemExit(1)
