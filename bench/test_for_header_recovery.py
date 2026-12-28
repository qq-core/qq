#!/usr/bin/env python3
"""Check loop separator recovery and exact repair edits in both compilers."""

import argparse
from pathlib import Path
import tempfile

from test_parser_hints import ROOT, diagnostic_signature, run


RANGE = '''const TITLE = "β"
main() uint:
 pos = 3
 n = 8
 sum = 0
 for i%spos..n:
  sum += i
 sum
'''
INDEXED = """main() uint:
 items = [2, 4, 8]
 total = 0
 for idx, value%sitems { total += idx + value }
 total
"""
GUARDED = """main():
 xs = [2, 4, 8]
 lo = 0
 hi = 4
 for i%s(lo +
  1)..=hi if i >= lo inv lo <= hi inv hi > 0:
  _ = i
 for idx, value in xs if idx < hi inv hi > lo { _ = value }
"""
SOFT = """invoke(f Fn()): f()
main():
 invoke(|| {
  xs = [2, 4, 8]
  for i%s
   xs
  { _ = i }
 })
"""
NESTED_SEMI = """make(cb Fn() uint) uint[1]: [cb()]
main():
 for i%smake(|| { n = 1; n }) { _ = i }
"""
BAD_HEADERS = (
    "i =",
    "i =:",
    "i = xs\n { _ = i }",
    "i =\n  xs:\n   _ = i",
    "i=0; i<4; i+=1 { _ = i }",
    "idx, value = 0..4: _ = idx + value",
    "i = 0..: _ = i",
    "i = xs if : _ = i",
    "i = xs inv : _ = i",
    "i = xs inv true if true: _ = i",
    "i = 0..4$: _ = i",
    r'i = xs if "\z" == "": _ = i',
)
MESSAGE = "write 'in' instead of '=' in a for loop"


def verify(exe: Path, source: Path, flags: tuple[str, ...]) -> None:
    for template, separator, replacement in (
        (RANGE, " = ", "in"),
        (RANGE, "=", " in "),
        (INDEXED, "= ", " in"),
        (INDEXED, " =", "in "),
        (GUARDED, " = ", "in"),
        (SOFT, "=", " in"),
        (NESTED_SEMI, " = ", "in"),
    ):
        text = template % separator
        at = text.index("=", text.index("for "))
        line = text.count("\n", 0, at) + 1
        col = at - text.rindex("\n", 0, at)
        raw = text.encode()
        start = len(text[:at].encode())
        source.write_bytes(raw)
        rc, row = run(exe, source, *flags)
        if rc != 1 or row["ok"] or diagnostic_signature(row) != [("E010", line, col, MESSAGE)]:
            raise AssertionError((exe, flags, text, rc, row))
        fix = row["errors"][0].get("fix")
        if fix != {"line": line, "p": [start, start + 1], "old": "=", "new": replacement}:
            raise AssertionError((exe, flags, text, fix))
        source.write_bytes(raw[:start] + fix["new"].encode() + raw[start + 1:])
        rc, row = run(exe, source, *flags)
        if rc or not row["ok"]:
            raise AssertionError((exe, flags, text, rc, row))

    source.write_text((RANGE % " = ").replace("sum += i", "sum += ()"), encoding="utf-8")
    rc, row = run(exe, source, *flags)
    if rc != 1 or diagnostic_signature(row) != [
        ("E010", 6, 8, MESSAGE),
        ("E010", 7, 10, "expected an expression inside '()'"),
    ]:
        raise AssertionError((exe, flags, rc, row))

    source.write_text((RANGE % " = ").replace("sum += i", "sum += i$"), encoding="utf-8")
    rc, row = run(exe, source, *flags)
    if rc != 1 or diagnostic_signature(row) != [
        ("E006", 7, 11, "unexpected character '$'"),
        ("E010", 6, 8, MESSAGE),
    ] or "fix" not in row["errors"][1]:
        raise AssertionError((exe, flags, rc, row))

    for head in BAD_HEADERS:
        text = "main():\n xs = [2, 4, 8]\n for " + head
        at = text.index("=", text.index("for "))
        line, col = 3, at - text.rindex("\n", 0, at)
        source.write_text(text, encoding="utf-8")
        rc, row = run(exe, source, *flags)
        at_eq = [e for e in row.get("errors", []) if (e["line"], e["col"]) == (line, col)]
        if rc != 1 or not any(e["code"] == "E010" for e in at_eq) or any("fix" in e for e in at_eq):
            raise AssertionError((exe, flags, text, rc, row))

    source.write_text(INDEXED % "==", encoding="utf-8")
    rc, row = run(exe, source, *flags)
    if rc != 1 or any(e["msg"] == MESSAGE or "fix" in e for e in row.get("errors", [])):
        raise AssertionError((exe, flags, rc, row))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-for-header-recovery-") as raw:
        source = Path(raw) / "loop.qq"
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            for flags in ((), ("--safety-cfg-cutover",)):
                verify(exe, source, flags)
    print("for header recovery passed")


if __name__ == "__main__":
    main()
