#!/usr/bin/env python3
"""Check formatted call diagnostics at the argument or receiver that owns the cleanup."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import tempfile

if __package__:
    from .cases import build_cases
    from .test_scfg_cutover_gate import ROOT, check
else:
    from cases import build_cases
    from test_scfg_cutover_gate import ROOT, check

MESSAGES = {
    "E116": "type mismatch: expected 'str', got 'Buf' (bind the buffer as b and pass b.as_str())",
    "E123": "bind the formatted buffer before borrowing it as an argument",
}


def cases():
    matrix = {c.name: c.code for c in build_cases()}
    for effect in ("mutation", "close", "mixed"):
        name = "receiver_formatted_" + effect
        yield name, matrix[name], [("E123", 18, 39)]
    for name, line, col in (("receiver_format_owned", 3, 34), ("receiver_format_result", 3, 36),
                            ("receiver_format_borrowed", 2, 27), ("d1_fstr_const_bytes_ret_e116", 4, 51)):
        yield name, matrix[name], [("E116", line, col)]
    yield "receiver_format_opaque", matrix["receiver_format_opaque"], [("E122", 4, 31)]
    for name in ("receiver_formatted_borrow", "receiver_formatted_transfer", "receiver_format_copy"):
        yield name, matrix[name], []
    named = """import std/str
struct Own: n uint
Own.close(): _=0
Own.touch(a,b *str.Buf) uint uses alloc { a.push("more"); n+b.len }
f() uint uses alloc:
 buf=str.buf_from("initial")
 Own{}.touch(b=&f"v{1}" a=&buf)
"""
    yield "mutable_sibling", named, []
    yield "mutable_format", named.replace('b=&f"v{1}" a=&buf', 'a=&f"v{1}" b=&buf'), [("E123", 7, 2)]
    select = """select(left,right str) str: right
f() uint uses alloc: select(left=f"v{1}" right="x").len
"""
    yield "independent_slot", select, []
    yield "retained_slot", select.replace('left=f"v{1}" right="x"', 'right=f"v{1}" left="x"'), [("E116", 2, 35)]
    yield "retained_pair", """struct Pair: a,b str
pair(left,right str) Pair: Pair{left,right}
f() uint uses alloc: pair(right=f"v{1}" left=f"v{2}").b.len
""", [("E116", 3, 33), ("E116", 3, 46)]
    yield "independent_record", """struct Size: n uint
size(s str) Size: Size{s.len}
f() uint uses alloc: size(f"v{1}").n
""", []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if os.path.samefile(*binaries):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_format_", dir=ROOT / "target") as folder:
        for count, (name, source, wanted) in enumerate(cases(), 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            first, second = (check(binary, path) for binary in binaries)
            assert first == second, (name, first, second)
            actual, other, rows = first
            assert actual == Counter(wanted) and not other, (name, wanted, actual, rows)
            for item in rows:
                row = json.loads(item)
                if row["code"] == "E122":
                    assert row["msg"].startswith("callee may retain formatted argument"), (name, row)
                else:
                    assert row["msg"] == MESSAGES[row["code"]], (name, row)
    print(f"Both compilers passed {count} formatted argument checks")


if __name__ == "__main__":
    main()
