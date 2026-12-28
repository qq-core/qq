#!/usr/bin/env python3
"""Check calls through a record address that retains read-only string inputs."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .test_scfg_cutover_gate import ROOT, check
else:
    from test_scfg_cutover_gate import ROOT, check


def cases():
    map_record = """import std/map

struct Names: bare, spare map.StrMap

record(mp *map.StrMap,key str,id uint) uses alloc: mp.set(key,if mp.has(key): 0 else: id)

Names.probe(key str) uses alloc:
"""
    yield "copied_map_address", map_record + """ p=&bare
 record(p,key,1)
 record(p,key,2)
""", ()
    yield "map_method_then_call", map_record + """ bare.set(key,1)
 record(&bare,key,2)
""", ()
    yield "retained_vector_element", """import std/vec

remember(v *Vec<str>,key str) uses alloc: v.push(key)
struct State: v Vec<str>

State.probe(key str) uses alloc:
 remember(&v,key)
 remember(&v,key)
""", ()
    yield "retained_inline_element", """struct Table: text str[2]

record(t *Table,i uint,key str): t.text[i]=key

probe(key str):
 t=Table{}
 record(&t,0,key)
 record(&t,1,key)
""", ()
    yield "writable_string_slot", """struct Table: text str[2], link *str

replace(t *Table, out *str):
 *t.link = "first"
 *out = "second"

probe(key str):
 t = Table{link=&key}
 t.text[0] = key
 replace(&t, &key)
""", (("E132", 10, 2),)
    yield "writable_string_backing", """import std/map

struct State: m map.StrMap, data []byte
State.close() uses alloc: m.close()

record(s *State,key str) uses alloc: s.m.set(key,2)
change(s *State,key str) uses alloc:
 s.data[0]++
 s.m.set(key,2)

probe(src []byte) uses alloc:
 use p=State{m=map.str_new(),data=src}
 key=src as str
 p.m.set(key,2)
 change(&p,key)
""", (("E132", 15, 2),)
    yield "retained_string_escape", """import std/map
import std/str

record(m *map.StrMap, key str) uses alloc: m.set(key,2)

probe(m *map.StrMap) uses alloc:
 use b = str.buf_from("ab")
 record(m, b.as_str())
""", (("E122", 8, 2),)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if binaries[0].samefile(binaries[1]):
        parser.error("Stage 0 and Selfhost must be distinct binaries")
    passed = total = 0
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_retained_input_", dir=ROOT / "target") as folder:
        for name, source, expected in cases():
            total += 1
            path = Path(folder) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            first, second = (check(binary, path) for binary in binaries)
            if first != second or first[1] or first[0] != Counter(expected):
                print("FAIL", name, first[:2], second[:2], "expected", expected)
                continue
            passed += 1
    print(f"Retained string inputs passed {passed}/{total} paired cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
