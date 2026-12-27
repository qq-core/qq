#!/usr/bin/env python3
"""Keep optional binding recovery from changing which variable gets written."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SHADOW = b"""pick(o ?uint) uint:
 x=9
 if true:
  let x=o @else return 0
  _=x
 x
main() uint: pick(3)
"""
MESSAGE = "optional 'let' bindings require 'else:' or 'else { ... }'"


def invoke(exe, path, *args):
    return subprocess.run(
        [str(exe), *args, path.name], cwd=path.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1"),
        capture_output=True, timeout=25, check=False,
    )


def check(exe, path, status, *flags):
    result = invoke(exe, path, "check", "--json", *flags)
    assert (result.returncode, result.stderr) == (status, b""), (exe, flags, result)
    row = json.loads(result.stdout)
    assert row["ok"] is (status == 0), row
    return row


def check_missing_block(exe, path, source):
    parts = source.split(b"@")
    raw = b"".join(parts)
    path.write_bytes(raw)
    expected = []
    before = b""
    for part in parts[:-1]:
        before += part
        line, col = 1 + before.count(b"\n"), len(before.rsplit(b"\n", 1)[-1]) + 1
        expected.append(("E010", line, col, MESSAGE))
    for flags in ((), ("--fix", "--dry-run"), ("--fix",)):
        row = check(exe, path, 1, *flags)
        assert [(e["code"], e["line"], e["col"], e["msg"]) for e in row["errors"]] == expected, row
        assert all("fix" not in e for e in row["errors"]), row
        assert not row.get("edits") and path.read_bytes() == raw, row


def check_depth_limit(exe, path):
    prefix = b"pick(o ?uint) uint { let x=o @else return "
    suffix = b"; x }\nother(o ?uint) uint { let z=o @else return 1; z }\n"
    check_missing_block(exe, path, prefix + b"(" * 168 + b"0" + b")" * 168 + suffix)
    raw = (prefix + b"(" * 169 + b"0" + b")" * 169 + suffix).replace(b"@", b"")
    path.write_bytes(raw)
    row = check(exe, path, 1, "--fix")
    errors = row["errors"]
    assert [(e["code"], e["line"], e["col"]) for e in errors] == [
        ("E010", 1, 30), ("E020", 1, 211),
    ], row
    assert errors[0]["msg"] == MESSAGE, row
    assert all("fix" not in e for e in errors) and not row.get("edits"), row
    assert path.read_bytes() == raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-let-else-fix-") as raw:
        path = Path(raw) / "main.qq"
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            check_missing_block(exe, path, SHADOW)
            check_missing_block(exe, path, b"f(o ?uint) uint uses io { let x=o @else exit(7); x }\n")
            check_missing_block(exe, path, b"f(o ?uint,b bool) uint uses io:\n if b: let x=o @else exit(7)\n 1\n")
            check_missing_block(exe, path, b"f(o ?uint) uint!bad { let x=o @else bad(7); x }\n")
            check_missing_block(exe, path, b"f(o ?uint) uint { let x=o @else return 0 let y=o @else return 1; x+y }\n")
            indented = SHADOW.replace(b"@else return 0", b"@else\n   return 0")
            crlf = indented.replace(b"x=9", b"x=9\n // \xf0\x9f\x8c\xbf").replace(b"\n", b"\r\n")
            check_missing_block(exe, path, crlf)
            check_depth_limit(exe, path)

            for source, status in (
                (SHADOW.replace(b"@else", b"else:"), 9),
                (SHADOW.replace(b"@else return 0", b"else { return 0 }"), 9),
                (SHADOW.replace(b"let x=o @else", b"x=o else"), 3),
            ):
                path.write_bytes(source)
                assert check(exe, path, 0) == {"ok": True}
                result = invoke(exe, path, "run", "-t", "interp")
                assert (result.returncode, result.stdout, result.stderr) == (status, b"", b""), (exe, result)

            # An initializer's own else does not turn an ordinary local into a guard.
            ordinary = b"f(b bool) uint { let x=if b: 3 else: 9; x }\n"
            path.write_bytes(ordinary)
            edit, = check(exe, path, 1, "--fix", "--dry-run")["edits"]
            lo, hi = edit["p"]
            assert ordinary[lo:hi] == b"let " and edit["s"] == "", edit

    print("PASS optional binding diagnostics and edit safety in both compilers")


if __name__ == "__main__":
    main()
