#!/usr/bin/env python3
"""Check formatted call diagnostics at the argument or receiver that owns the cleanup."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
from shutil import copytree
import tempfile

if __package__:
    from .cases import build_cases
    from .test_scfg_cutover_gate import ROOT, check
else:
    from cases import build_cases
    from test_scfg_cutover_gate import ROOT, check

BYTE_MISMATCH = "type mismatch: expected 'const []byte', got 'Buf' (bind the buffer and keep it alive while using the byte view)"
MESSAGES = {
    "E116": "type mismatch: expected 'str', got 'Buf' (bind the buffer as b and pass b.as_str())",
    "E123": "bind the formatted buffer before borrowing it as an argument",
}
NAMESAKE = """copy_within<T>(a []T,dst,src,n uint):
 assert(n<=1)
 if n==1: trust {a[dst]=a[src]}
"""


def cases():
    matrix = {c.name: c.code for c in build_cases()}
    for effect in ("mutation", "close", "mixed"):
        name = "receiver_formatted_" + effect
        yield name, matrix[name], [("E123", 18, 39)]
    for name, line, col in (("receiver_format_owned", 3, 34), ("receiver_format_result", 3, 36),
                            ("receiver_format_borrowed", 2, 27)):
        yield name, matrix[name], [("E116", line, col)]
    for name, line, col in (("d1_fstr_const_bytes_ret_e116", 4, 51), ("d1_fstr_const_bytes_iface_e116", 6, 82)):
        yield name, matrix[name], [("E116", line, col, BYTE_MISMATCH)]
    mixed = """struct Pair: text str,bs const []byte
pair(left str,right const []byte) Pair: Pair{left,right}
"""
    yield "retained_views", mixed + 'f() uint uses alloc: pair(right=f"v{1}" left=f"v{2}").bs.len\n', [
        ("E116", 3, 33, BYTE_MISMATCH), ("E116", 3, 46)]
    yield "bound_views", mixed + """f() uint uses alloc:
 use b=f"v{1}"
 use s=f"v{2}"
 pair(right=b left=s.as_str()).bs.len
""", []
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

    yield "json_owned_error", """import std/json_builder as jb
import std/str
type Problem=invalid(str.Buf)
message(key,value str) str.Buf uses alloc:
 obj=jb.new(1)
 obj.add_str(key,value)
 obj.into_buf()
check(k,v str) uint!Problem uses alloc:
 fail invalid(message(f"{k} key",f"{v} must be an array"))
""", []
    yield "json_array_and_escape", """import std/json
import std/json_builder as jb
import std/str
write(a *jb.Arr,b *str.Buf,n uint) uses alloc:
 a.add_str(f"item {n}")
 json.push_escaped(b,f"item {n}")
""", []
    yield "json_returns_input", """import std/json_builder as jb
save(s str) str uses alloc:
 obj=jb.new()
 obj.add_str("detail",s)
 s
read(n uint) str uses alloc: save(f"v{n}")
""", [("E116", 6, 35)]

    yield "sdk_copy_within", """import std/str
import std/bytes

touch(s str) byte:
 a byte[2]=['a','b']
 bytes.copy_within(a[..],0,1,1)
 assert(s=="7")
 a[0]

test "read the formatted string and copy a local byte":
 n=7
 assert(touch(f"{n}")=='b')
""", []
    yield "sdk_copy_within_record", """import std/str
import std/mem as mover

struct Sample: n uint

touch(s str) uint:
 a Sample[3]=[Sample{1},Sample{2},Sample{3}]
 mover.copy_within(a[..],0,1,2)
 assert(s=="7")
 assert(a[1].n==3)
 a[0].n

test "read the formatted string and copy a local record":
 n=7
 assert(touch(f"{n}")==2)
""", []
    yield "sdk_copy_within_real_store", """import std/str
import std/bytes

struct Sink: text str

touch(out *Sink,s str):
 a byte[2]=['a','b']
 bytes.copy_within(a[..],0,1,1)
 assert(a[0]=='b')
 out.text=s

test "retain the borrowed string in the caller":
 out=Sink{}
 n=7
 touch(&out,f"{n}")
 assert(out.text=="7")
""", [('E122', 15, 13)]
    for kind, module in (("local", "mem"), ("nested_sdk", "std/copy_fixture/mem")):
        yield kind + "_copy_within", f"""import {module} as local_mem
import std/str

touch(s str) byte:
 a byte[2]=['a','b']
 local_mem.copy_within(a[..],0,1,1)
 assert(s=="7")
 a[0]

test "keep the conservative rule for an unrelated module":
 n=7
 assert(touch(f"{{n}}")=='b')
""", [('E122', 12, 15)]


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
            std = ROOT / "std"
            if name == "local_copy_within":
                path.with_name("mem.qq").write_text(NAMESAKE)
            elif name == "nested_sdk_copy_within":
                std = Path(folder) / "sdk"
                copytree(ROOT / "std", std, symlinks=True)
                nested = std / "copy_fixture"
                nested.mkdir()
                (nested / "mem.qq").write_text(NAMESAKE)
            first, second = (check(binary, path, std=std) for binary in binaries)
            if first != second:
                raise AssertionError((name, first, second))
            actual, other, rows = first
            if actual != Counter(site[:3] for site in wanted) or other:
                raise AssertionError((name, wanted, actual, rows))
            messages = {site[:3]: site[3] for site in wanted if len(site) == 4}
            for item in rows:
                row = json.loads(item)
                code, message = row["code"], row["msg"]
                matches = (message.startswith("callee may retain formatted argument") if code == "E122"
                           else message == messages.get((code, row["line"], row["col"]), MESSAGES[code]))
                if not matches:
                    raise AssertionError((name, row))
    print(f"Both compilers passed {count} formatted argument checks")


if __name__ == "__main__":
    main()
