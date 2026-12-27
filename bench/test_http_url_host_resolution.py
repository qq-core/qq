#!/usr/bin/env python3
"""Check the HTTP URL host-resolution regression on Stage 0 and Selfhost."""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import sys

if __package__:
    from .test_stdlib_inline import ROOT, check
else:
    from test_stdlib_inline import ROOT, check

SOURCE = "tests/qq/http_url_host_resolution.qq"
EXPECTED = Counter((
    (SOURCE, "get_url resolves an unreserved percent escape in the URI host"),
    (SOURCE, "get_url rejects unsupported IPvFuture before dialing"),
))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target" / "release" / "qqc")
    args = parser.parse_args()
    runs = ((args.qqc, "native", False, "Stage 0 native"),
            (args.qq, "interp", True, "Selfhost strict interpreter"),
            (args.qq, "native", False, "Selfhost native"),
            (args.qq, "x86_64-linux", False, "Selfhost x86-64"),
            (args.qq, "aarch64-linux", False, "Selfhost AArch64 QEMU"))
    for compiler, target, strict, label in runs:
        count = check(compiler, target, strict, (SOURCE,), EXPECTED, timeout=90)
        print(f"PASS {label} {count} HTTP URL tests", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as error:
        print(f"FAIL {error}", file=sys.stderr)
        raise SystemExit(1)
