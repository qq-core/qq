#!/usr/bin/env python3
"""Check lexer diagnostics and escape recovery in both compilers."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RAW_HASH = "hash-delimited raw strings are unsupported. Use an ordinary string with escaped double quotes."
HASH_COMMENT = "replace '#' with '//' to start a line comment"


def diagnostic(text, code, *messages):
    source, *parts = text.split("@")
    expected = []
    for part, message in zip(parts, messages, strict=True):
        line = source.count("\n") + 1
        col = len(source.rsplit("\n", 1)[-1].encode()) + 1
        expected.append((code, line, col, message))
        source += part
    return source, expected


def unknown_escape(text, scalar):
    return diagnostic(text, "E007", f"unknown escape '\\{scalar}'")


def fstr_escape(text, *scalars):
    return diagnostic(text, "E003", *(f"unknown escape '\\{c}' in f-string" for c in scalars))


HEX = r"invalid \xHH escape in f-string"
UNICODE = (r"Unsupported Unicode escape. Use UTF-8 in strings or \xHH for bytes."
           " Double the backslash to keep the escape.")
FSTR_UNICODE = (r"Unsupported Unicode escape in f-string text. Use UTF-8 or \xHH for bytes."
                " Double the backslash and any braces to keep the escape text.")
FSTR_BYTES = r'''main() uses alloc:
 got=f"\n\r\t\0\\\"\'\x00\xFf\x7b\x7D{{}}:{1:02x}"
 assert(got.as_str()=="\n\r\t\0\\\"\'\x00\xFF{}{}:01")
 nested=f"{f\"café{4}\\q\"}"
 assert(nested.as_str()=="café4\\q")
 assert("\\u0073"==r"\u0073" && "\\u0073"!="s")
 literal=f"\\u{{1f41a}} {1}"
 assert(literal.as_str()==r"\u{1f41a} 1")
'''


CASES = {
    "two_byte_escape": unknown_escape(r"value() byte: @'\é'", "é"),
    "three_byte_escape": unknown_escape(r"value() byte: @'\界'", "界"),
    "four_byte_escape": unknown_escape(r"value() byte: @'\🐚'", "🐚"),
    "ascii_escape": unknown_escape(r"value() byte: @'\q'", "q"),
    "string_escape": unknown_escape(r'value() str: @"\é"', "é"),
    "interpolated_char": unknown_escape(r'''value(): _=f"{@'\é'}"''', "é"),
    "interpolated_string": unknown_escape(r'value(): _=f"{\"é\" == @\"\界\"}"', "界"),
    "unicode_escape": diagnostic(r'value() str: @"\u0073ervice"', "E007", UNICODE),
    "wide_byte_escape": diagnostic(r"value() byte: @'\U'", "E007", UNICODE),
    "interpolated_unicode": diagnostic(r'value(): _=f"{\"s\" == @\"\u0073\"}"', "E007", UNICODE),
    "bad_hex": diagnostic(r'value() str: @"\xG0"', "E007", r"invalid \xHH escape"),
    "unescaped_char": diagnostic("value() byte: @'é'", "E004", "char literal must be a single ASCII byte"),
    "unexpected_char": diagnostic("value() byte: @界 1", "E006", "unexpected character '界'"),
    "valid_escapes": (r'''byte_value() byte: '\xE9'
text_value() str: "é\n\x61"
raw_value() str: r"\é"''', []),
    "fstr_scalars": fstr_escape(r'value(n uint): _=f"café@\é@\界@\🐚{n}"', "é", "界", "🐚"),
    "fstr_braces": fstr_escape(r'value(n uint): _=f"@\{@\}{n}"', "{", "}"),
    "fstr_hex_empty": diagnostic(r'value(): _=f"@\x"', "E003", HEX),
    "fstr_hex_short": diagnostic(r'value(): _=f"@\xF"', "E003", HEX),
    "fstr_hex_recovery": diagnostic(r'value(n uint): _=f"@\xG0@\x0G@\x{n}@\q"', "E003",
                                   HEX, HEX, HEX, r"unknown escape '\q' in f-string"),
    "fstr_line_break": diagnostic('value(): _=f"@\\\n"', "E003", "backslash followed by a line break in f-string"),
    "fstr_unicode": diagnostic(r'value(): _=f"@\u0073ervice {1}"', "E003", FSTR_UNICODE),
    "fstr_braced_unicode": diagnostic(r'value(): _=f"@\u{0061}"', "E003", FSTR_UNICODE),
    "fstr_nested_unicode": diagnostic(r'value(): _=f"{f\"café@\U00000073\"}"', "E003", FSTR_UNICODE),
    "fstr_multiline": fstr_escape('value(n uint): _=f"café{\n n\n }界@\\q{n}"', "q"),
    "fstr_nested": fstr_escape(r'value(n uint): _=f"é@\q{f\"{(\"界\").len}@\🐚\"}@\q"', "q", "🐚", "q"),
    "raw_hash": diagnostic('value() str: r@#"{"key":1}"#', "E006", RAW_HASH),
    "raw_hashes": diagnostic('value() str: r@###"text"###', "E006", RAW_HASH),
    "hash_after_ident": diagnostic('value() str: word_r@#"text"', "E006", HASH_COMMENT),
    "hash_after_selector": diagnostic('value() str: obj.r@#"text"', "E006", HASH_COMMENT),
    "hash_with_space": diagnostic('value() str: r@## "text"', "E006", HASH_COMMENT),
    "hash_comment": diagnostic('@#"note"\nmain(): {}', "E006", HASH_COMMENT),
    "raw_hash_repair": (r'value() str: "{\"key\":1}"', []),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-lex-escape-") as tmp:
        cwd = Path(tmp)
        tools = (args.qqc.resolve(), args.qq.resolve())
        for name, (text, expected) in CASES.items():
            path = cwd / f"{name}.qq"
            path.write_text(text + "\n", encoding="utf-8")
            for tool in tools:
                cmd = [tool, "check", "--json", "--no-cache", path.name]
                result = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=20)
                assert result.stdout and not result.stderr, (tool, name, result)
                row = json.loads(result.stdout)
                errors = row.get("errors", [])
                actual = [(e["code"], e["line"], e["col"], e["msg"]) for e in errors]
                assert result.returncode == bool(expected) and row["ok"] == (not expected), (tool, name, row)
                assert actual == expected and all(e["file"] == path.name for e in errors), (tool, name, row)
        path = cwd / "fstr_bytes.qq"
        path.write_text(FSTR_BYTES, encoding="utf-8")
        for tool in tools:
            result = subprocess.run([tool, "run", "-t", "interp", path.name], cwd=cwd, env=env,
                                    capture_output=True, timeout=20)
            assert result.returncode == 0 and not result.stdout and not result.stderr, (tool, result)
    print(f"PASS {len(CASES)} lexer cases and f-string byte output in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
