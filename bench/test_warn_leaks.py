#!/usr/bin/env python3
"""Check E131 for projected owners and rejected assignments to managed bindings."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """mut trace=0
struct Leaf: n uint
Leaf.close() uses state: trace+=n
struct View: leaf Leaf, text str
unused() uint: 7
main() uses state:
 owner=Leaf{1}
 _="é"; _=View{Leaf{2},"a"}.text==View{Leaf{3},"b"}.text
"""
# The two sites share a line and message. The prefix makes character and byte columns differ.
LINE = SOURCE.splitlines()[7]
STARTS = [LINE.index(f"View{{Leaf{{{n}") for n in (2, 3)]
TEXT_SITES = [(8, start + 1) for start in STARTS]
JSON_SITES = [(8, len(LINE[:start].encode()) + 1) for start in STARTS]


MANAGED = """mut trace=0
struct Hold: n uint
Hold.close() uses state: trace+=n
struct View: hold Hold, text str
plain() uses state:
 use x=Hold{1}
 x=Hold{2}
 _=View{Hold{3},"a"}.text=="a"
tuple() uses state:
 use x=Hold{1}
 x, n=(Hold{2},3)
 _=n
main() uses state:
 plain()
 tuple()
"""

VIEW_COERCE = """import std/str
enum ViewE: S(str)
mut g = str.Buf{}
alias_buf() str.Buf uses state: trust { str.Buf{ptr=g.ptr len=g.len cap=g.cap} }
fresh_buf() str.Buf uses alloc: str.buf_from("ok")
measure(s str) uint: s.len
take_v(v ViewE) uint: match v { ViewE.S(s): s.len }
main() uses alloc state:
 _ = measure(alias_buf())
 s = f"x={alias_buf()}"
 s.close()
 _ = take_v(ViewE.S(alias_buf()))
 _ = measure(fresh_buf())
 t = f"y={fresh_buf()}"
 t.close()
 _ = take_v(ViewE.S(fresh_buf()))
struct Wrap: field str.Buf
make_env(__env Wrap,b bool) str.Buf uses alloc:
 if b: return __env.field
 str.buf_from("ok")
probe(w Wrap,b bool) uint uses alloc:
 measure(make_env(w,b))
"""


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def check(tool, folder, source, *flags, expect_success=False):
    return subprocess.run(
        [tool, "check", *flags, source], cwd=folder, capture_output=True,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1"),
        text=True, check=expect_success, timeout=20,
    )


def verify(tool, folder):
    quiet = check(tool, folder, "warn.qq", expect_success=True)
    require("E131" not in quiet.stdout + quiet.stderr, quiet)
    for flags in ((), ("--dead",), ("--fix", "--dry-run")):
        text = check(tool, folder, "warn.qq", "--warn-leaks", *flags, expect_success=True)
        sites = re.findall(r"warn\.qq:(\d+):(\d+): warning\[E131\]", text.stderr)
        require([(int(line), int(col)) for line, col in sites] == TEXT_SITES, text)
        result = check(tool, folder, "warn.qq", "--warn-leaks", "--json", *flags, expect_success=True)
        report = json.loads(result.stdout)
        require(report["ok"] and not result.stderr, result)
        require([(w["line"], w["col"]) for w in report["warnings"] if w["code"] == "E131"] == JSON_SITES, result)
        require(("warn.unused" in text.stdout + text.stderr) == ("--dead" in flags), text)
        require(("warn.unused" in report.get("dead", "")) == ("--dead" in flags), result)


def verify_reassignments(tool, folder):
    message = "cannot reassign 'x' while managed by 'use'/'defer'"
    expected = [("E123", 7, 2, message), ("E123", 11, 2, message)]
    projection = "projecting from a temporary owner may leak, bind it for automatic cleanup"
    for mode in ((), ("--safety-cfg-shadow",)):
        for flags in ((), ("--warn-leaks",)):
            result = check(tool, folder, "managed.qq", *mode, *flags, "--json")
            report = json.loads(result.stdout)
            errors = [(d["code"], d["line"], d["col"], d["msg"]) for d in report["errors"]]
            warnings = [(d["code"], d["line"], d["col"], d["msg"]) for d in report.get("warnings", [])]
            require((result.returncode, report["ok"], errors) == (1, False, expected), (tool, mode, result))
            require(warnings == ([("E131", 8, 4, projection)] if flags else []), (tool, mode, result))


def verify_view_coercions(tool, folder):
    projection = "projecting from a temporary owner may leak, bind it for automatic cleanup"
    expected = [
        ("E131", 9, 14, projection),
        ("E131", 10, 11, projection),
        ("E131", 12, 21, projection),
        # An ordinary parameter named __env still carries the caller's storage.
        ("E131", 22, 10, projection),
    ]
    for mode in ((), ("--safety-cfg-cutover",)):
        quiet = check(tool, folder, "view_coerce.qq", *mode, "--json", expect_success=True)
        require(json.loads(quiet.stdout).get("warnings", []) == [], (tool, mode, quiet))
        result = check(tool, folder, "view_coerce.qq", *mode, "--warn-leaks", "--json", expect_success=True)
        report = json.loads(result.stdout)
        warnings = [(w["code"], w["line"], w["col"], w["msg"]) for w in report.get("warnings", [])]
        require(report["ok"] and warnings == expected, (tool, mode, warnings, result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_warn_leaks_") as td:
        folder = Path(td)
        (folder / "warn.qq").write_text(SOURCE, encoding="utf-8")
        (folder / "managed.qq").write_text(MANAGED, encoding="utf-8")
        (folder / "view_coerce.qq").write_text(VIEW_COERCE, encoding="utf-8")
        for compiler in (args.qq, args.qqc):
            verify(compiler.resolve(), folder)
            verify_reassignments(compiler.resolve(), folder)
            verify_view_coercions(compiler.resolve(), folder)
    print("PASS projection warnings and rejected managed assignments in both stages")


if __name__ == "__main__":
    main()
