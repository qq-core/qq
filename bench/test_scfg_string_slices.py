#!/usr/bin/env python3
"""Check which storage backs a substring in the Safety CFG."""
import argparse
from pathlib import Path
import tempfile

from cases import Case
from safety_cfg_cutover import GateError, ROOT, invoke
from scfg_cutover_report import SCFG_CODES
from scfg_test_args import parse_compilers


def cases():
    for name, params, uses, expr in (
        ("literal", "n uint", "", '"abc"'),
        ("argument", "n uint", " uses io", "arg(i)"),
        ("parameter_element", "n uint, args const []str", "", "args[i]"),
    ):
        yield name, [], f"""tail({params}) str{uses}:
 out=""
 for i..n:
  s={expr}
  out=s[1..]
 out
"""
    yield "projected_result", [], """struct Config: value str
config() Config uses io:
 s=arg(0)
 Config{value=s[1..]}
"""
    yield "rebound_descriptor", [], """tail(flag bool) str:
 s="abc"
 out=s[1..]
 if flag: s="def"
 out
"""
    yield "scan_parameter", [], """scan(s str) Vec<str> uses alloc:
 parts=vec.new<str>()
 while s.len>0:
  parts.push(s[..1])
  s=s[1..]
 parts
"""
    yield "byte_parameter", [], """read(s bytes) byte:
 part=s[..1]
 s=s[1..]
 part[0]
"""
    yield "descriptor_address", [("E130", 4, 4)], """read(s,t str) uint:
 p=&s
 s=t
 (*p).len
"""
    yield "rebound_backing", [("E130", 7, 2)], """read(s str) uint:
 data=[65 as byte,66 as byte]
 s=data[..] as str
 tail=s[1..]
 s=""
 data[1]=67
 tail.len
"""
    yield "rebound_element", [("E130", 5, 2)], """read(s bytes) byte:
 p=s[..]
 s=s[1..]
 s[0]=0
 p[1]
"""
    yield "local_escape", [("E122", 1, 1)], """tail() str:
 data=[65 as byte,66 as byte,67 as byte]
 s=data[..] as str
 s[1..]
"""
    for write, expected in (("data[2]=68", [("E130", 7, 2)]), ("other[1]=90", [])):
        yield write, expected, f"""read() byte:
 data=[65 as byte,66 as byte,67 as byte]
 other=[88 as byte,89 as byte]
 s=data[..] as str
 tail=s[1..]
 {write}
 tail[1]
"""

    yield "projected_record_input", [], r'''import std/serde
import std/str

struct Child: note str,owned str.Buf
struct Entry: tag str,child Child

test "a nested record retains the same input bytes":
 v=serde.from_json<Entry>("{\"tag\":\"left\",\"child\":{\"note\":\"right\",\"owned\":\"buf\"}}")?
 assert(v.tag=="left"&&v.child.note=="right"&&v.child.owned=="buf")
'''
    yield "projected_record_owner", [('E130', 12, 2)], r'''import std/str

struct Child: src str,owned str.Buf
struct Row: inner Child

touch(dst *Child) uses alloc: dst.owned.reserve(1024)
probe(src str,dst *Row) uint uses alloc:
 dst.inner.src=src
 old=dst.inner.owned.as_str()
 for f in Row.fields:
  touch(f.ptr(dst))
 old.len+src.len
'''
    deferred = r'''struct Reader: src str,pos uint
struct Row: src str
Reader.next(out *Row) bool { if pos>=src.len: return false; out.src=src; pos++; true }
read(src str,f Fn(const *Row) void):
 r=Reader{src}; row=Row{}
 while r.next(&row): f(&row as const *Row)
Row.replace() { defer { src="" } }
Row.width() uint { replace(); src.len }
Row.value() str: src
check() uint:
 seen=0
 read("abc",|row| { if row.width()!=0: seen+=row.value().len })
 seen
'''
    # A deferred write makes width a mutating method, even through replace.
    yield "projected_record_const", [("E114", 12, 24)], deferred
    mutable = deferred.replace("Fn(const *Row)", "Fn(*Row)").replace("&row as const *Row", "&row")
    yield "projected_record_deferred", [("E130", 6, 8)], mutable


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    binaries, mode = parse_compilers(parser)
    total = failures = 0
    with tempfile.TemporaryDirectory(prefix="scfg_string_slices_") as folder:
        for name, expected, code in cases():
            total += 1
            case = Case(name, "temporal", "check", "pass", code)
            (Path(folder) / case.src_rel).write_text(code, encoding="utf-8")
            frontend_ok = all(tag in SCFG_CODES for tag, _, _ in expected)
            ok = True
            for binary in binaries:
                try:
                    rows, marker, status = invoke(binary, case, case.src_rel, folder, ROOT, (), 60,
                                                  require_solver_work=True)
                    actual = sorted((r["code"], r["line"], r["col"]) for r in rows
                                    if r["level"] == "error" and r["file"] == case.src_rel)
                    if (marker["frontend_ok"] != frontend_ok or status != int(bool(expected))
                            or actual != expected or len(rows) != len(expected)):
                        raise GateError(f"expected {expected}, got {rows}")
                except GateError as error:
                    print("FAIL", name, binary, error)
                    ok = False
            failures += not ok
    print(f"String slices passed {total - failures}/{total} {mode} cases")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
