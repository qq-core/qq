#!/usr/bin/env python3
"""Check call effects on fixed arrays and views of the same storage."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

from test_scfg_cutover_gate import ROOT, check
from scfg_test_args import matching_results, parse_compilers


def cases():
    head = "struct Data: n uint\nstruct Env: kept *Data, values {ty}\n"
    write = "write(e *Env, i uint) uses mem: {lhs}\n"
    body = "read(e *Env, i uint) uint uses mem:\n saved={binding}\n {call}(e,i)\n {read}\n"
    for name, ty, lhs, binding, read, forward, stale in (
        ("constant", "uint[2]", "e.values[0]=9", "e.kept", "saved.n", False, False),
        ("forwarded", "uint[2]", "e.values[i]=9", "e.kept", "saved.n", True, False),
        ("compound", "uint[2]", "e.values[i]+=9", "e.kept", "saved.n", False, False),
        ("same_array", "uint[2]", "e.values[i]=9", "e.values[..]", "saved[0]", True, True),
        ("slice", "[]uint", "e.values[i]=9", "e.kept", "saved.n", False, True),
        ("array_pointer", "*uint[2]", "(*e.values)[i]=9", "e.kept", "saved.n", False, True),
    ):
        relay = "relay(e *Env, i uint) uses mem: write(e,i)\n" if forward else ""
        src = head.format(ty=ty) + write.format(lhs=lhs) + relay
        src += body.format(binding=binding, read=read, call="relay" if forward else "write")
        yield name, src, [("E130", len(src.splitlines()), 2)] if stale else []
    yield "nested_record", """struct Data: n uint
struct Section: values uint[2]
struct Env: kept *Data, section Section
write(e *Env, i uint) uses mem: e.section.values[i]=9
read(e *Env, i uint) uint uses mem:
 saved=e.kept
 write(e,i)
 saved.n
""", []
    yield "stored_alias", """struct Env: kept *uint, values uint[2]
write(e *Env, i uint) uses mem: e.values[i]=9
read() uint uses mem:
 e Env
 e.kept=&e.values[0]
 saved=e.kept
 write(&e,0)
 *saved
""", [("E130", 8, 3)]
    yield from frame_address()


def frame_address():
    yield "scalar_slot", "read(item uint,out *?*uint): *out=&item\n", [("E122", 1, 30)]
    record = "struct Input: count uint\n"
    yield "value_slot", record + "read(item Input,out *?*uint): *out=&item.count\n", [("E122", 2, 31)]
    yield "pointer_field", record + "read(item *Input,out *?*uint): *out=&item.count\n", []
    yield "global_field", record + """mut saved ?*uint=none
read(item Input) uses state: saved=&item.count
""", [("E122", 3, 30)]
    yield "indirect_global", """import std/str
struct Input: data str.Buf, count uint

invoke(call fn(Input) uint) uint uses alloc:
 call(Input{data=str.buf_from("ok")})
mut saved ?*uint=none
read(item Input) uint uses state alloc:
 saved=&item.count
 item.data.len
run() uint uses alloc state: invoke(read)
""", [("E122", 5, 2), ("E122", 8, 2)]
    yield "descriptors", """struct Data: count *uint, word str, values []uint
struct Row: cells Data[2]
read(item Data,out *?*uint): *out=item.count
text(p *str) str: *p
caller_data(row Row) str: text(&row.cells[1].word)
caller_slice(row Row) *uint: &row.cells[0].values[1]
caller_array(row *Row) **uint: &row.cells[1].count
slot(row Row) *str: &row.cells[1].word
direct(p *uint) **uint: &p
""", [("E122", 8, 1), ("E122", 9, 1)]
    yield "indexed_forward", """struct Cell: word str
struct Grid: row Cell[2]
identity(p *str) *str: p
value(p *str) str: *p
copied(g Grid,i uint) *str { p=&g.row[i].word; p }
relay(g Grid) *str: identity(&g.row[0].word)
loaded(g Grid) str { p=&g.row[1].word; value(p) }
known(g Grid) *str { f=identity; f(&g.row[0].word) }
""", [("E122", 5, 1), ("E122", 6, 1), ("E122", 8, 1)]
    yield "copied_parameter_pointer", """struct Row: slot,other **uint
address(p *uint,q **uint) **uint:
 row=Row{&p,q}
 row.slot
conditional(p,x *uint,q,r **uint,f bool) **uint:
 p=x
 slot=if f: &p else: r
 pair=Row{slot,q}
 row=pair
 row.slot
loaded(p,x *uint,q **uint) *uint:
 p=x
 pair=Row{&p,q}
 row=pair
 *row.slot
sibling(p *uint,q **uint) **uint:
 pair=Row{&p,q}
 row=pair
 row.other
struct Value: item *uint
value(p,x *uint) *uint:
 p=x
 row=Value{p}
 row.item
""", [("E122", 2, 1), ("E122", 5, 1)]
    yield "copied_slice_backing", """struct Row: slot,other *[]uint, view []uint
loaded(s,v []uint,o *[]uint) []uint:
 pair=Row{&s,o,v}
 row=pair
 (*row.slot)[1..]
sibling(s,v []uint,o *[]uint) []uint:
 row=Row{&s,o,v}
 (*row.other)[..]
field(s,v []uint,o *[]uint) []uint:
 row=Row{&s,o,v}
 row.view[..]
backing(s,v []uint,o *[]uint) []uint:
 a=[1,2]
 s=a[..]
 row=Row{&s,o,v}
 (*row.slot)[..]
struct BytesRow: slot *bytes
loaded_bytes(b bytes) bytes:
 row=BytesRow{&b}
 (*row.slot)[..]
struct PointerRow: slot,other **uint
slot_slice(p *uint,q **uint) []*uint uses mem:
 row=PointerRow{&p,q}
 row.slot[..1]
other_slice(p *uint,q **uint) []*uint uses mem:
 row=PointerRow{&p,q}
 row.other[..1]
""", [("E122", 12, 1), ("E122", 22, 1)]
    yield "recursive_field", """struct Item: next *Item, value uint
next(p *Item) *Item: p.next
follow(item Item) *Item: next(&item)
""", []
    yield "copied_slot", record + """read(item Input,out *?*uint):
 p=&item.count
 *out=p
""", [("E122", 4, 2)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    compilers, mode = parse_compilers(parser)
    (ROOT / "target").mkdir(exist_ok=True)
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_parameter_array_", dir=ROOT / "target") as folder:
        for name, source, expected in cases():
            total += 1
            path = Path(folder) / (name + ".qq")
            path.write_text(source, encoding="utf-8")
            results = [check(binary, path) for binary in compilers]
            first = results[0]
            if not matching_results(results) or first[0] != Counter(expected) or first[1]:
                print(f"FAIL {name}", [item[:2] for item in results], "expected", expected)
            else:
                passed += 1
    print(f"Parameter array effects passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
