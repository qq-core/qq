#!/usr/bin/env python3
"""Check the diagnostic and repair for an indented boolean continuation."""

import argparse
from pathlib import Path
import tempfile

from test_parser_hints import ROOT, diagnostic_signature, run

HEADING = "same(a, b, c, d uint) bool:\n return "
MESSAGE = ("expected an expression before '&&'. If this continues the previous line, "
           "wrap the whole expression in parentheses")


def verify(exe: Path, source: Path, flags: tuple[str, ...]) -> None:
    for comment in ("", " // Compare the rest\n"):
        expr = f"a == b\n{comment}  && c == d"
        source.write_text(HEADING + expr + "\n", encoding="utf-8")
        rc, row = run(exe, source, *flags)
        if rc != 1 or diagnostic_signature(row) != [("E010", 3 + bool(comment), 3, MESSAGE)]:
            raise AssertionError((exe, flags, row))
        source.write_text(HEADING + "(" + expr + ")\n", encoding="utf-8")
        rc, row = run(exe, source, *flags)
        if rc or row.get("ok") is not True or diagnostic_signature(row):
            raise AssertionError((exe, flags, expr, row))
    source.write_text("main():\n return\n  && true\n", encoding="utf-8")
    rc, row = run(exe, source, *flags)
    if rc != 1 or diagnostic_signature(row) != [("E010", 3, 3, MESSAGE)]:
        raise AssertionError((exe, flags, row))
    source.write_text(HEADING + "a == b\n  && c == d\n pub = true\n", encoding="utf-8")
    rc, row = run(exe, source, *flags)
    expected = [("E010", 3, 3, MESSAGE), ("E010", 4, 2, "'pub' is reserved. Use a different name")]
    if rc != 1 or diagnostic_signature(row) != expected:
        raise AssertionError((exe, flags, row))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-multiline-logic-") as tmp:
        source = Path(tmp) / "case.qq"
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            for flags in ((), ("--safety-cfg-cutover",)):
                verify(exe, source, flags)
    print("PASS 24 checks for the indented boolean continuation")


if __name__ == "__main__":
    main()
