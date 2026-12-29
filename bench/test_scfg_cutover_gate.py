#!/usr/bin/env python3
"""Require local cutover diagnostics at the ordinary checker's recorded sites."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .safety_cfg_cutover import ROOT, GateError, check_report, signature
else:
    from safety_cfg_cutover import ROOT, GateError, check_report, signature


def cases():
    receiver = """struct Data: x uint
struct View: p const *Data
Data.view() View: View{p=self}
make(n uint) Data: Data{x=n}
"""
    yield "temporary_receiver_return", [("E122", 5, 1)], receiver + "escape() View: make(1).view()\n"
    yield "temporary_receiver_external", [], receiver + """View.get() const *Data: p
wrap(p const *Data) View: View{p=p}
pass(p const *Data) const *Data: p
forward(p const *Data) const *Data: wrap(p).get()
borrow(p const *Data) View: p.view()
deref(p const *Data) View: (*pass(p)).view()
deref_cast(p const *Data) View: ((*pass(p)) as Data).view()
read() uint:
 v=make(1).view()
 v.p.x
"""
    yield "temporary_enum_receiver_return", [("E122", 5, 1)], """enum Data: empty,value(uint)
struct View: p const *Data
Data.view() View: View{p=self}
make(n uint) Data: Data.value(n)
escape() View: make(1).view()
"""
    yield "temporary_enum_receiver_cast", [("E122", 5, 1)], """enum Data: empty,value(uint)
struct View: p const *Data
Data.view() View: View{p=self}
make(n uint) Data: Data.value(n)
escape() View: (make(1) as Data).view()
"""
    owned = """import std/str
struct Data: x uint
make(n uint) Data: Data{x=n}
"""
    yield "temporary_receiver_owned_view", [("E122", 6, 1)], owned + """struct View: b str.Buf,p const *Data
Data.view() View uses alloc: View{b=str.buf_from("view"),p=self}
escape() View uses alloc: make(1).view()
"""
    yield "temporary_receiver_owned_field_view", [("E122", 6, 1)], owned + """struct View: b str.Buf,p const *uint
Data.view() View uses alloc: View{b=str.buf_from("view"),p=&self.x}
escape() View uses alloc: make(1).view()
"""
    yield "temporary_receiver_owned_external", [], """import std/str
struct Data: p const *uint
struct View: b str.Buf,p const *uint
Data.view() View uses alloc: View{b=str.buf_from("view"),p=self.p}
wrap(p const *uint) Data: Data{p=p}
forward(p const *uint) View uses alloc: wrap(p).view()
"""
    yield "literal_length_dead", [], """f(p *uint) *uint:
 v=1
 if "abc".len!=3: return &v
 p
"""
    yield "literal_length_live", [('E122', 3, 19)], """f(p *uint) *uint:
 v=1
 if "abc".len==3: return &v
 p
"""
    yield "fixed_array_length_dead", [], """f(a uint[2],p *uint) *uint:
 v=1
 if a.len!=2: return &v
 p
"""
    yield "dynamic_length_live", [('E122', 3, 15)], """f(s str,p *uint) *uint:
 v=1
 if s.len!=3: return &v
 p
"""
    yield "fixed_array_length_operand_effect", [('E130', 9, 2)], """import std/str
resize(b *str.Buf) uint[2] uses alloc:
 b.push("more")
 [1,2]
f() byte uses alloc:
 use b=str.buf_from("hello")
 view=b.as_str()
 if resize(&b).len!=2: return 0
 view[0]
"""
    byte_copy = """import std/vec

struct Context: tag uint

struct Vm:
 sm *Context
 mem Vec<byte>
 argv_n Vec<uint>
 mask Vec<byte>

Vm.close() uses alloc { mem.close(); argv_n.close(); mask.close() }

payload(vm *Vm, n uint) *byte uses mem:
 if n==0: return vm.mem.ptr
 vm.mem.ptr + n

init(sm *Context, s str, bm Vec<byte>) Vm uses alloc mem:
 vm = Vm{=sm mem=vec.zeros<byte>(40) argv_n=vec.new<uint>() mask=bm}
 dp = payload(&vm, s.len)
 if s.len > 0: memcpy(dp, s.ptr, s.len)
 vm.argv_n.push(s.len)
 vm

run(sm *Context, argv const []str) uint uses alloc mem:
 use v=init(sm,argv[0],vec.new<byte>())
 v.argv_n[0]+uint(v.mem[3])

check_context(sm *Context) uint uses alloc mem:
 use args=vec.new<str>()
 args.push("abc")
 run(sm,args.as_slice())

main() uint uses alloc mem:
 sm=Context{tag=7}
 check_context(&sm)-100
"""
    yield "local_string_byte_copy", [], byte_copy
    indexed = byte_copy.replace("s str, bm", "argv const []str, bm").replace(
        " dp = payload", " s=argv[0]\n dp = payload").replace("init(sm,argv[0],", "init(sm,argv,")
    yield "indexed_string_byte_copy", [], indexed
    mixed = byte_copy.replace("n uint) *byte", "n uint, out *byte) *byte").replace(
        "if n==0: return vm.mem.ptr", "if n==0: return out").replace(
        " dp = payload(&vm, s.len)", " alternate = byte(0)\n dp = payload(&vm, s.len,&alternate)")
    yield "mixed_string_byte_copy", [("E130", 26, 2), ("E130", 27, 2), ("E122", 32, 2)], mixed
    cell = """import std/cell
eat(c cell.Cell<uint>) uint: c.get()
"""
    yield "closure_pointer_close", [("E123", 6, 2), ("E130", 7, 5), ("E130", 7, 18)], """import std/str
main() int uses alloc:
 use b = str.buf_from("clos-ptr-0123456789abcdef")
 s = b.as_str()
 g = || &b
 g().close()
 if s.len > 0 && s[0] == 'c': return 1
 0
"""
    yield "interface_pointer_close", [("E130", 13, 5), ("E130", 13, 18)], """import std/str
iface Getter:
 get() *str.Buf
struct Hold: b str.Buf
Hold.close() uses alloc: b.close()
Hold.get() *str.Buf: &b
kill(g Getter) uses alloc:
 g.get().close()
main() int uses alloc:
 use h = Hold{b=str.buf_from("iface-ptr-0123456789abcdef")}
 s = h.b.as_str()
 kill(&h as Getter)
 if s.len > 0 && s[0] == 'i': return 1
 0
"""
    yield "returned_pointer_assign", [("E123", 6, 2), ("E130", 7, 5), ("E130", 7, 18)], """import std/str
get_p(b *str.Buf) *str.Buf: b
main() int uses alloc:
 use b = str.buf_from("deref-assign-0123456789abcdef")
 s = b.as_str()
 *get_p(&b) = str.buf_from("replaced-0123456789abcdef")
 if s.len > 0 && s[0] == 'd': return 1
 0
"""
    yield "cell_move", [("E123", 6, 10)], cell + """main() int:
 c = cell.new<uint>(7)
 a = eat(c)
 b = eat(c)
 if a + b == 14: return 1
 0
"""
    yield "cell_pointer_after_move", [("E130", 7, 2), ("E130", 8, 5)], cell + """main() int:
 c = cell.new<uint>(7)
 p = &c
 _ = eat(c)
 p.set(9)
 if p.get() == 9: return 1
 0
"""
    yield "cell_partial_move", [("E123", 6, 10)], """import std/cell
struct Wrap: c cell.Cell<uint>, k uint
eat(c cell.Cell<uint>) uint: c.get()
main() int:
 w = Wrap{c=cell.new<uint>(5), k=1}
 _ = eat(w.c)
 if w.c.get() == 5: return 1
 0
"""
    yield "cell_capture_after_move", [("E130", 7, 5)], cell + """main() int:
 c = cell.new<uint>(11)
 f = || c.get()
 _ = eat(c)
 if f() == 11: return 1
 0
"""
    yield "cell_branch_move", [("E123", 7, 5)], cell + """main() int:
 c = cell.new<uint>(1)
 if true:
  _ = eat(c)
 if c.get() == 1: return 1
 0
"""
    yield "cell_deref_copy", [("E123", 5, 7)], """import std/cell
main() int:
 c = cell.new<uint>(1)
 p = &c
 c2 = *p
 c2.set(2)
 if c.get() == 1: return 1
 0
"""
    yield "declaration_initialized", [], """struct Row: name str,count uint
struct Table: name str
Table.measure() uint:
 rows=[Row{name=name count=0}]
 rows[0]=Row{name=name count=1}
 rows[0].count
measure(t const *Table) uint: t.measure()
"""

    yield "nested_initialized", [], """struct Row: name str,count uint
struct Rows: rows Row[1]
struct Table: name str
Table.measure() uint:
 local=Rows{rows=[Row{name=name count=0}]}
 local.rows[0].count++
 local.rows[0].count
measure(t const *Table) uint: t.measure()
"""

    yield "address_roundtrip", [], """struct Row: name str,count uint
struct Table: name str
Table.measure() uint:
 rows=[Row{name=name count=0}]
 (*(&rows))[0]=Row{name=name count=1}
 rows[0].count
measure(t const *Table) uint: t.measure()
"""

    yield "array_pointer_deref_write", [('E114', 7, 25)], """struct Point: value uint
struct Row: data *Point
struct Table: data *Point
Table.update():
 rows=[Row{data=data}]
 *rows[0].data=Point{value=2}
update(t const *Table): t.update()
"""

    yield "call_returned_place_write", [('E114', 8, 25)], """struct Point: value uint
struct Row: data *Point
struct Table: data *Point
route(p *Point) *Point: p
Table.update():
 rows=[Row{data=data}]
 route(rows[0].data).value=2
update(t const *Table): t.update()
"""

    yield "index_call_local_write", [('E114', 10, 31)], """struct Row: name str,count uint
struct Table: name str,pos uint
Table.next() uint:
 pos++
 0
Table.measure() uint:
 rows=[Row{name=name count=0}]
 rows[next()]=Row{name=name count=1}
 rows[0].count
measure(t const *Table) uint: t.measure()
"""
    yield "return_nested_closure", [("E130", 8, 6), ("E122", 4, 12), ("E122", 4, 17)], """import std/str
main() int uses alloc:
 use b = str.buf_from("3level-outer-0123456789abcdef")
 f1 = || { || { || b.as_str() } }
 f2 = f1()
 f3 = f2()
 b.push("xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx")
 s = f3()
 if s.len > 0 && s[0] == '3': return 1
 0
"""
    yield "sibling_closures", [("E130", 8, 5), ("E130", 8, 18)], """import std/str
main() int uses alloc:
 use b = str.buf_from("two-clos-0123456789abcdef")
 reader = || b.as_str()
 writer = || b.push("xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx")
 s = reader()
 writer()
 if s.len > 0 && s[0] == 't': return 1
 0
"""
    yield "cell_view", [("E134", 5, 6), ("E134", 5, 2), ("E130", 7, 6)], """import std/cell
import std/str
main() int uses alloc:
 use b = str.buf_from("cell-view-0123456789abcdef")
 c = cell.new<str>(b.as_str())
 b.push("xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx")
 s = c.get()
 if s.len > 0 && s[0] == 'c': return 1
 0
"""
    yield "shared_cell", [("E134", 3, 1)], """import std/par
import std/cell
f(sh *par.Shared<cell.Cell<uint>>) uint:
 sh.as_ref().get()
main() int:
 0
"""
    yield "scalar_metadata", [("E130", 10, 6)], """struct Raw: p *byte, len uint
Raw.close(): _ = len
Raw.view() const *byte: p
Raw.shrink(): len = 0
main() int:
 x byte = 65
 r = Raw{p=&x, len=1}
 v = r.view()
 r.shrink()
 if *v == 65: return 1
 0
"""

    loan = """ n=1
 p=&n
"""
    for name, signature, value, expected in (
        ("constant_match", "()", "false", []),
        ("runtime_match", "(c bool)", "c", [("E130", 7, 3)]),
    ):
        yield name, expected, f"""f{signature} uint:
{loan} match {value}:
  true: n+=1
  false: _=n
 *p
"""
    yield "match_named_pattern", [("E130", 8, 3)], f"""const NOPE bool=false
f() uint:
{loan} match false:
  true | NOPE: n+=1
  _: _=n
 *p
"""
    cleanup = """mut tick=0
struct Temp: n uint
Temp.close() uses state: tick+=1
check() uint uses state:
 p=&tick
"""
    for name, patterns, expected in (
        ("match_expression_order", "false | true", []),
        ("match_live_cleanup", "true", [("E130", 7, 5)]),
    ):
        yield name, expected, cleanup + " v=match !true { " + patterns + ": 1, _: Temp{1}.n }\n v+*p\n"
    yield "match_scrutinee_effect", [("E130", 8, 3)], """mut tick=0
touch() bool uses state { tick+=1; true }
check() uint uses state:
 p=&tick
 match touch() && false:
  true: _=0
  false: _=1
 *p
"""


def check(binary, path, *, std=ROOT / "std"):
    process = subprocess.run([binary, "check", "--json", "--safety-cfg-cutover", path],
                             cwd=ROOT, env=dict(os.environ, QQ_STD=str(std)),
                             text=True, capture_output=True, timeout=60)
    data = json.loads(process.stdout)
    rows = check_report(data, process.returncode, require_solver_work=True)
    if data["safety_cfg_cutover"].get("summaries_converged") is not True:
        raise GateError("summaries did not converge")
    local = Counter((row["code"], row["line"], row["col"]) for row in rows
                    if row["level"] == "error" and (ROOT / row["file"]).resolve() == path)
    return local, len(rows) - sum(local.values()), signature(rows, path.parent)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if os.path.samefile(*binaries):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    total = matched = local_hits = 0
    with tempfile.TemporaryDirectory(prefix="scfg_gate_", dir=ROOT / "target") as folder:
        for name, expected, source in cases():
            total += 1
            path = Path(folder) / (name + ".qq")
            path.write_text(source)
            try:
                first, second = (check(binary, path) for binary in binaries)
            except (GateError, OSError, ValueError, subprocess.TimeoutExpired) as error:
                print("FAIL", name, error)
                continue
            actual, other, _ = first
            if all({row[0] for row in result[0]} >= {row[0] for row in expected}
                   for result in (first, second)):
                local_hits += 1
            if first != second:
                print("FAIL", name, "compiler diagnostics differ", list(actual), list(second[0]))
            elif actual != Counter(expected) or other:
                print("FAIL", name, "expected", expected, "local", sorted(actual.elements()), "other", other)
            else:
                matched += 1
    print(f"Cutover gate passed {matched}/{total} paired cases, local code coverage {local_hits}/{total}")
    return int(matched != total)


if __name__ == "__main__":
    raise SystemExit(main())
