#!/usr/bin/env python3
"""Check that an invalid escape consumes the complete source character."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def diagnostic(text, code, message):
    before, after = text.split("@")
    line = before.count("\n") + 1
    col = len(before.rsplit("\n", 1)[-1].encode()) + 1
    return before + after, [(code, line, col, message)]


def unknown_escape(text, scalar):
    return diagnostic(text, "E007", f"unknown escape '\\{scalar}'")


CASES = {
    "two_byte_escape": unknown_escape(r"value() byte: @'\é'", "é"),
    "three_byte_escape": unknown_escape(r"value() byte: @'\界'", "界"),
    "four_byte_escape": unknown_escape(r"value() byte: @'\🐚'", "🐚"),
    "ascii_escape": unknown_escape(r"value() byte: @'\q'", "q"),
    "string_escape": unknown_escape(r'value() str: @"\é"', "é"),
    "interpolated_char": unknown_escape(r'''value(): _=f"{@'\é'}"''', "é"),
    "interpolated_string": unknown_escape(r'value(): _=f"{\"é\" == @\"\界\"}"', "界"),
    "bad_hex": diagnostic(r'value() str: @"\xG0"', "E007", r"invalid \xHH escape"),
    "unescaped_char": diagnostic("value() byte: @'é'", "E004", "char literal must be a single ASCII byte"),
    "unexpected_char": diagnostic("value() byte: @界 1", "E006", "unexpected character '界'"),
    "valid_escapes": (r'''byte_value() byte: '\xE9'
text_value() str: "é\n\x61"
raw_value() str: r"\é"''', []),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-lex-escape-") as tmp:
        cwd = Path(tmp)
        for name, (text, expected) in CASES.items():
            path = cwd / f"{name}.qq"
            path.write_text(text + "\n", encoding="utf-8")
            for tool in (args.qqc.resolve(), args.qq.resolve()):
                cmd = [tool, "check", "--json", "--no-cache", path.name]
                result = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=20)
                assert result.stdout and not result.stderr, (tool, name, result)
                row = json.loads(result.stdout)
                errors = row.get("errors", [])
                actual = [(e["code"], e["line"], e["col"], e["msg"]) for e in errors]
                assert result.returncode == bool(expected) and row["ok"] == (not expected), (tool, name, row)
                assert actual == expected and all(e["file"] == path.name for e in errors), (tool, name, row)
    print(f"PASS {len(CASES)} escape and recovery cases in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
