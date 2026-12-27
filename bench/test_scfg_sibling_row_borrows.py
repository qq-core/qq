#!/usr/bin/env python3
"""Check calls that borrow an indexed record and a sibling destination."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .test_scfg_cutover_gate import ROOT, check
else:
    from test_scfg_cutover_gate import ROOT, check


ROWS = """import std/vec
import std/str
struct Row: value str.Buf, extra ?fn(uint)
struct Holder: rows vec.Vec<Row>, out str.Buf
copy(src const *Row,dst *str.Buf) uses alloc: dst.push(src.value.as_str())
probe(h *Holder) uses alloc:
 copy(&h.rows[0],&h.out)
"""

TABLE = """import std/vec
import std/str
struct Cell: k uint, n uint
struct Table:
 cells vec.Vec<Cell>
 ids vec.Vec<uint>
 columns vec.Vec<uint>
 pool str.Buf
 extra ?fn(uint)
struct Context: temporary vec.Vec<Table>, pool str.Buf
Table.cell(row,col uint) Cell:
 if row==99: return Cell{}
 if col==99: return Cell{k=1 n=ids[row]}
 cells[row*columns.len+col]
read(t const *Table,row,col uint,dst *str.Buf) Cell uses alloc:
 c=t.cell(row,col)
 if c.k<2: return c
 dst.push(t.pool.as_str())
 c
probe(ctx *Context,row,col uint) Cell uses alloc:
 read(&ctx.temporary[0],row,col,&ctx.pool)
"""


PAGER = """import std/vec
struct Disk: level uint
struct Wait: pending uint, callback fn(uint)
struct Pager: file Disk, files vec.Vec<Disk>, wait Wait
advance(d *Disk,w *Wait):
 d.level=w.pending
 w.callback(d.level)
 w.pending-=1
probe(p *Pager,i uint):
 advance(&p.file,&p.wait)
"""


def repeated_record():
    fields = "a,b,c,d,e,f,g,h"
    types = ["struct Level0: value uint"]
    for i in range(1, 4):
        types.append(f"struct Level{i}: {fields} Level{i - 1}")
    wait = "struct Wait: pending uint, data Level3, callback fn(uint)"
    return PAGER.replace("struct Wait: pending uint, callback fn(uint)", "\n".join([*types, wait]))


def distinct_record(count):
    types = [f"struct Item{i}: value uint" for i in range(count)]
    groups = []
    for start in range(0, count, 8):
        fields = ", ".join(f"f{i % 8} Item{i}" for i in range(start, min(start + 8, count)))
        groups.append(f"struct Group{start // 8}: {fields}")
    roots = ", ".join(f"g{i} Group{i}" for i in range(len(groups)))
    wait = "struct Wait: pending uint, data Data, callback fn(uint)"
    declaration = "\n".join([*types, *groups, f"struct Data: {roots}", wait])
    return PAGER.replace("struct Wait: pending uint, callback fn(uint)", declaration)


def cases():
    for name, ty in (("callback", "?fn(uint)"), ("ptr", "?*byte"), ("slice", "const []byte"), ("str", "str")):
        yield "unused_" + name, ROWS.replace("?fn(uint)", ty), None
    yield "named", ROWS.replace("copy(&h.rows[0],&h.out)", "copy(dst=&h.out,src=&h.rows[0])"), None
    yield "explicit_deref", ROWS.replace("src.value", "(*src).value"), None
    yield "unused_formal", ROWS.replace("src.value.as_str()", '"literal"'), None
    shadow = ROWS.replace("?fn(uint)", "?*byte")
    yield "shadow", shadow.replace(": dst.push(src.value.as_str())", ":\n src uint=1\n dst.push_u64(src)"), 2
    yield "same_slot", ROWS.replace("&h.out", "&h.rows[0].value"), 2
    shared = ROWS.replace("?fn(uint)", "str").replace("src.value.as_str()", "src.extra")
    shared = shared.replace(" copy(&", " h.rows[0].extra=h.out.as_str()\n copy(&")
    yield "shared_view", shared, 2
    forwarded = shared.replace("probe(", "wrap(src const *Row,dst *str.Buf) uses alloc: copy(src,dst)\nprobe(")
    yield "shared_forwarded", forwarded.replace(" copy(&", " wrap(&"), 2
    side_effect = ROWS.replace("probe(", 'index(h *Holder) uint uses alloc { h.out.push("seed"); 0 }\nprobe(')
    yield "index_effect", side_effect.replace("&h.rows[0]", "&h.rows[index(h)]"), 8
    yield "receiver_read", TABLE, None
    qualified = "import std/math\n" + TABLE.replace("c.k<2", "(c.k as f64)<math.E")
    yield "qualified_constant", qualified, None
    for name in ("size", "align"):
        yield "type_" + name, TABLE.replace("c.k<2", "c.k<uint." + name), None
    yield "receiver_same_slot", TABLE.replace("&ctx.pool)", "&ctx.temporary[0].pool)"), 2
    other = TABLE.replace("extra ?fn(uint)", "extra str")
    other = other.replace(" dst.push(t.pool.as_str())", " if col==7: dst.push(t.extra)\n else: dst.push(t.pool.as_str())")
    yield "branch_shared_view", other.replace(" read(&", " ctx.temporary[0].extra=ctx.pool.as_str()\n read(&"), 2
    yield "thin_callback", PAGER, None
    yield "thin_callback_indexed", PAGER.replace("&p.file,", "&p.files[i],"), None
    yield "closure_callback", PAGER.replace("fn(uint)", "Fn(uint)"), 2
    data = PAGER.replace("callback fn(uint)", "target ?*uint")
    yield "data_pointer", data.replace("w.callback(d.level)", "if q=w.target: *q=d.level"), 2
    repeated = repeated_record()
    yield "repeated_storage_types", repeated, None
    external = repeated.replace("callback fn(uint)", "callback fn(uint), tail ?*uint")
    external = external.replace(" w.pending-=1", " if q=w.tail: *q=d.level\n w.pending-=1")
    yield "late_external_storage", external, 2
    yield "wide_storage_types", distinct_record(84), None
    yield "storage_limit", distinct_record(132), 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if binaries[0].samefile(binaries[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_sibling_", dir=ROOT / "target") as folder:
        for name, source, column in cases():
            total += 1
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            first, second = (check(binary, path) for binary in binaries)
            expected = Counter([("E132", len(source.splitlines()), column)] if column else [])
            if first != second or first[1] or first[0] != expected:
                print("FAIL", name, first[:2], second[:2], "expected", expected)
                continue
            passed += 1
    print(f"Sibling row borrows passed {passed}/{total} paired cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
