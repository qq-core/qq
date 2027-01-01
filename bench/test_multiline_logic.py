#!/usr/bin/env python3
"""Check where a logical operator can continue across lines."""

import argparse
from pathlib import Path
import tempfile

from test_parser_hints import ROOT, diagnostic_signature, run

HEADING = "same(a, b, c, d uint) bool:\n return "
MESSAGE = ("expected an expression before '&&'. If this continues the previous line, "
           "wrap the whole expression in parentheses")


def verify(exe: Path, source: Path, flags: tuple[str, ...]) -> None:
    # Ignore comment and blank lines when finding the right operand.
    text = HEADING + "a == b && // First pair\n\n // Second pair\n  c == d\n"
    source.write_bytes(text.replace("\n", "\r\n").encode())
    rc, row = run(exe, source, *flags)
    if rc or row.get("ok") is not True or diagnostic_signature(row):
        raise AssertionError((exe, flags, text, row))

    # A generic cast can end with either angle token.
    source.write_text("""same(x,y *Vec<uint>,z,w *Vec<Vec<uint>>) bool uses mem:
 trust:
  return x==y as *Vec<uint> &&
   z==w as *Vec<Vec<uint>> ||
   false
""", encoding="utf-8")
    rc, row = run(exe, source, *flags)
    if rc or row.get("ok") is not True or diagnostic_signature(row):
        raise AssertionError((exe, flags, row))

    # Keep sibling and outer statements separate. Preserve the newline after a closure head.
    for prefix, rest in (
        (HEADING + "a == b &&", " c == d\n"),
        ("f(a,b bool) bool:\n if a:\n  return a ||", " b\n"),
        ("main():\n cb = ||", "  true\n _ = cb\n"),
    ):
        source.write_text(prefix + "\n" + rest, encoding="utf-8")
        rc, row = run(exe, source, *flags)
        errors = diagnostic_signature(row)
        at = ("E010", prefix.count("\n") + 1, len(prefix.splitlines()[-1]) + 1)
        if rc != 1 or not errors or errors[0][:3] != at:
            raise AssertionError((exe, flags, prefix, row))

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
    print("PASS 44 checks for multiline logical expressions")


if __name__ == "__main__":
    main()
