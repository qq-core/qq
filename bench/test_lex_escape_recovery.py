#!/usr/bin/env python3
"""Check lexer diagnostics and escape recovery in both compilers."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RAW_INTERP = "Bind the hash-delimited raw string to a local before using it in an f-string interpolation."
RAW_CLOSE = "unterminated raw string literal. Close with a quote and the same number of '#' characters."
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
 vt,ff=('\v','\f')
 assert(vt==11 && ff==12 && "\v\f"=="\x0b\x0c")
 assert(r"\v\f"=="\\v\\f")
 controls=f"\v{ff:c}\f{f\"{vt:c}\v\"}{\"\f\"}"
 assert(controls.as_str()=="\x0b\x0c\x0c\x0b\x0b\x0c")
 nested=f"{f\"café{4}\\q\"}"
 assert(nested.as_str()=="café4\\q")
 assert("\\u0073"==r"\u0073" && "\\u0073"!="s")
 literal=f"\\u{{1f41a}} {1}"
 assert(literal.as_str()==r"\u{1f41a} 1")
'''


RAW_TEXT = r'r#"pattern: "[A-Za-z]+\s+post""#'
RAW_BLOCK = r'''r##"line "quote" // raw
    second "# }\
 end"##'''
RAW_BYTES = r'''first(one,two str) str { _=two; one }
main() uses alloc io {
 puts(f"{f\"{\"a\"==first("x" "==r#") || \"b\"=="x"}\"}".as_str())
 puts(f"{f\"{\"a\"==first("==r#" two="x") || \"b\"=="x"}\"}".as_str())
 text=__TEXT__
 puts(f"{text}".as_str())
 puts(__BLOCK__) // trailing comment
 puts("after raw")
}
'''.replace("__TEXT__", RAW_TEXT).replace("__BLOCK__", RAW_BLOCK)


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
    "embedded_quote": diagnostic('main():\n s=r"{"@key":1}"', "E010",
                                 "unexpected 'key' in statement (use 'r#\"...\"#' to keep double quotes inside the string)"),
    "spaced_word": diagnostic('main():\n s="a" @key"b"', "E010", "unexpected 'key' in statement"),
    "tight_args": ('pick(a,b,c str) str: b\nmain():\n key="ok"\n _=pick("a"key"b")', []),
    "raw_absorbed_if": diagnostic(
        'sink(s str): _=s\nf(b bool):\n sink(r##"π@##)\n if b:\n  sink(r##"yes"##)\n else:\n  sink("no")\n @+@1',
        "E010", "this raw string includes the 'if' before 'else'. Check for a missing quote before the closing hashes",
        "expected expression, found '+'", "unexpected integer in statement",
    ),
    "raw_contains_if": ('f(b bool) str:\n if b:\n  return r#"a#)\n if b:\n  sink(r#"yes"#\n else:\n  return "no"', []),
    "raw_hash_unclosed": diagnostic('value() str: @r##"partial"#', "E003", RAW_CLOSE),
    "raw_hash_extra": diagnostic('value() str: r#"a"#@#', "E006", HASH_COMMENT),
    "raw_hash_in_fstr": diagnostic('value(): _=f"{r@#"x"#}"', "E006", RAW_INTERP),
    "raw_hash_in_escaped_fstr": diagnostic(r'value(): _=f"{r@#\"x\"#}"', "E006", RAW_INTERP),
    # The quote after a is part of the string, so the hash is outside it.
    "raw_hash_mixed_args": (
        r'value(): _=f"{f\"{"a\"==first("x" "==r#") || \"b"=="x"}\"}"',
        [("E006", 1, 39, RAW_INTERP), ("E010", 1, 32, "unexpected trailing tokens in f-string interpolation")],
    ),
    "raw_hash_mixed_named": diagnostic(
        r'value(): _=f"{f\"{"a\"==first("==r@#" two="x") || \"b"=="x"}\"}"', "E006", RAW_INTERP,
    ),
    "hash_after_ident": diagnostic('value() str: word_r@#"text"', "E006", HASH_COMMENT),
    "hash_after_selector": diagnostic('value() str: obj.r@#"text"', "E006", HASH_COMMENT),
    "hash_with_space": diagnostic('value() str: r@## "text"', "E006", HASH_COMMENT),
    "hash_comment": diagnostic('@#"note"\nmain(): {}', "E006", HASH_COMMENT),
}


def invoke(cwd, env, tool, *args):
    return subprocess.run([tool, *args], cwd=cwd, env=env, capture_output=True, timeout=20)


def check_runtime(cwd, env, tools, path, expected):
    for tool in tools:
        run = invoke(cwd, env, tool, "run", "-t", "interp", path.name)
        if (run.returncode, run.stdout, run.stderr) != (0, expected, b""):
            raise AssertionError((tool, path.name, expected, run))


def check_raw_bytes(cwd, env, tools, ending):
    suffix = "lf" if ending == "\n" else "crlf"
    path = cwd / f"raw_{suffix}.qq"
    path.write_bytes(RAW_BYTES.replace("\n", ending).encode())
    literals = tuple(raw.replace("\n", ending).encode() for raw in (RAW_TEXT, RAW_BLOCK))
    want = (b"false\nfalse\n" + literals[0][3:-2] + b"\n" + literals[1][4:-3] + b"\nafter raw\n")
    check_runtime(cwd, env, tools, path, want)
    for mode in ("--canon", "--pretty", "--dense"):
        fmt = invoke(cwd, env, tools[1], "fmt", mode, path.name)
        if fmt.returncode or fmt.stderr or not all(raw in fmt.stdout for raw in literals):
            raise AssertionError((path.name, mode, fmt))
        formatted = cwd / f"{path.stem}_{mode[2:]}.qq"
        formatted.write_bytes(fmt.stdout)
        again = invoke(cwd, env, tools[1], "fmt", mode, formatted.name)
        if (again.returncode, again.stdout, again.stderr) != (0, fmt.stdout, b""):
            raise AssertionError((formatted.name, "formatter is not idempotent", again))
        check_runtime(cwd, env, tools, formatted, want)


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
                for profile in ((), ("--safety-cfg-cutover",)):
                    result = invoke(cwd, env, tool, "check", "--json", "--no-cache", *profile, path.name)
                    if not result.stdout or result.stderr:
                        raise AssertionError((tool, name, profile, result))
                    row = json.loads(result.stdout)
                    errors = row.get("errors", [])
                    actual = [(e["code"], e["line"], e["col"], e["msg"]) for e in errors]
                    if result.returncode != bool(expected) or row["ok"] != (not expected):
                        raise AssertionError((tool, name, profile, result.returncode, row))
                    if actual != expected or any(e["file"] != path.name for e in errors):
                        raise AssertionError((tool, name, profile, expected, row))
        path = cwd / "fstr_bytes.qq"
        path.write_text(FSTR_BYTES, encoding="utf-8")
        check_runtime(cwd, env, tools, path, b"")
        for ending in ("\n", "\r\n"):
            check_raw_bytes(cwd, env, tools, ending)
    print(f"PASS {len(CASES)} lexer cases plus formatted raw and f-string byte output in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
