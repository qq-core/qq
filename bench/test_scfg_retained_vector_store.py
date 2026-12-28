#!/usr/bin/env python3
"""Check retained vector contents without treating them as destination aliases."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from safety_cfg_cutover import ROOT, check_report, function_coverage


SOURCE = """import std/str
import std/vec

retain(first,second str,out *vec.Vec<str>) uses alloc:
 out.push(first)
 out.push(second)

maybe(p const *str.Buf,t bool) ?str:
 if t: return p.as_str()
 none

check(t bool) byte uses alloc:
 a=str.buf_from("first")
 b=str.buf_from("second")
 out=vec.new<str>()
 value=maybe(&a,t) ?? "other"
 retain(value,b.as_str(),&out)
 {owner}.push("x")
 {read}
"""
CASES = (
    ("unrelated", "b", "a.as_str()[0]", ()),
    ("retained_second", "b", "out[1][0]", ("E130",)),
    ("retained_conditional", "a", "out[0][0]", ("E130",)),
)
MIXED = """import std/vec
{decl}struct Row: key,val str, kind {kind}
fill(source str,out *vec.Vec<Row>) uses alloc:
 first=source[0..1]
 out.push(Row{{first,first,{a}}})
 second=source[1..2]
 out.push(Row{{second,second,{b}}})
{hold} third=source[2..3]
 out.push(Row{{third,third,{a}}})
{read}"""

OPTIONAL_TEXT_INPUT = """struct F: name str
struct S: fields Vec<F>
item(sm const *S,i uint) ?F:
 if i<sm.fields.len: sm.fields[i] else: none
"""
OPTIONAL_TEXT = OPTIONAL_TEXT_INPUT + """names(sm const *S,out *Vec<str>) uses alloc:
 f=item(sm,0) else return
 out.push(f.name)
 out.push(f.name)
"""
HELD_TEXT_TABLE = OPTIONAL_TEXT_INPUT + """names(sm const *S,out *Vec<str>) uint uses alloc:
 row=item(sm,0) else return 0
 out.push(row.name)
 table=out.as_const_slice()
 out.push(row.name)
 table[0].len
"""
LOCAL_TEXT_BACKING = "import std/str\n" + OPTIONAL_TEXT_INPUT + """names(sm const *S,out *Vec<str>) uses alloc:
 row=item(sm,0) else return
 out.push(row.name)
 use local=str.buf_from("short lived")
 out.push(local.as_str())
"""

GLOBAL_MOVE = """import std/str
import std/vec
struct Row: text str.Buf, view str, marker uint
Row.close() uses alloc: text.close()
mut rows vec.Vec<Row>
mut fields vec.Vec<*uint>

publish(row Row) uint uses state alloc:
 row.marker=1
 rows.push(row)
 rows.len
literal() uint uses state alloc:
 publish(Row{text=str.buf_from("kept") view="static"})
local() uint uses state alloc:
 row=Row{text=str.buf_from("kept")}
 publish(row)
borrowed() uint uses state alloc:
 buf=str.buf_from("local")
 publish(Row{text=str.buf_from("kept") view=buf.as_str()})

publish_address(row Row) uint uses state alloc:
 fields.push(&row.marker)
 rows.push(row)
 rows.len
address() uint uses state alloc:
 publish_address(Row{text=str.buf_from("kept")})
"""


# A newly stored view must preserve the lifetime of its source and earlier views.
ORDER = """import std/str
import std/vec
emit(v str,out *vec.Vec<str>) uses alloc: out.push(v)
append(out *vec.Vec<str>,pool *str.Buf) uses alloc:
 pool.push("x")
 out.push(pool.as_str())
reverse(out *vec.Vec<str>,pool *str.Buf) uses alloc:
 out.push(pool.as_str())
 pool.push("x")
write(out *vec.Vec<str>,pool *str.Buf,b bool) bool uses alloc:
 if b: return false
 pool.push("x")
 emit(pool.as_str(),out)
 true
relay(out *vec.Vec<str>,pool *str.Buf,b bool)!bad uses alloc:
 write(out,pool,b) else { pool.truncate(0); fail bad }
late(out *vec.Vec<str>,pool *str.Buf,b bool)!bad uses alloc:
 write(out,pool,b) else { pool.truncate(0); fail bad }
 pool.push("y")
fresh() uint uses alloc:
 pool=str.buf_from("a"); out=vec.new<str>()
 append(pool=&pool,out=&out)
 out[0].len
stale() uint uses alloc:
 pool=str.buf_from("a"); out=vec.new<str>()
 reverse(&out,&pool)
 out[0].len
success(b bool) uint!bad uses alloc:
 pool=str.buf_from("a"); out=vec.new<str>()
 relay(&out,&pool,b)?
 out[0].len
after(b bool) uint!bad uses alloc:
 pool=str.buf_from("a"); out=vec.new<str>()
 late(&out,&pool,b)?
 out[0].len
later() uint uses alloc:
 pool=str.buf_from("a"); out=vec.new<str>()
 append(&out,&pool)
 pool.push("y")
 out[0].len
earlier() uint uses alloc:
 pool=str.buf_from("a"); out=vec.new<str>()
 old=pool.as_str()
 append(&out,&pool)
 old.len
publish(out *vec.Vec<str>,pool *str.Buf,b bool) uses alloc:
 if b { a=[""]; a[0]=pool.as_str(); out.push(a[0]); pool.push("bad"); return }
 pool.push("x")
 out.push(pool.as_str())
peek(b bool) uint uses alloc:
 pool=str.buf_from("a"); out=vec.new<str>()
 publish(&out,&pool,b)
 out[0].len
seed(out *vec.Vec<str>,pool *str.Buf) uses alloc:
 a=[""]; a[0]=pool.as_str(); out.push(a[0])
previous() uint uses alloc:
 pool=str.buf_new(); out=vec.new<str>()
 seed(&out,&pool)
 append(&out,&pool)
 out[0].len
stash(result *str,pool *str.Buf):
 a=[""]; a[0]=pool.as_str(); *result=a[0]
hidden(out *vec.Vec<str>,pool *str.Buf) uses alloc:
 old=""; stash(&old,pool)
 pool.push("x")
 retain(old,pool.as_str(),out)
mixed() uint uses alloc:
 pool=str.buf_new(); out=vec.new<str>()
 hidden(&out,&pool)
 out[0].len
seeded() uint uses alloc:
 pool=str.buf_with_cap(1); out=vec.new<str>()
 pool.push("x"); out.push("y")
 append(&out,&pool)
 out[1].len
retain(a,b str,out *vec.Vec<str>) uses alloc { out.push(a); out.push(b) }
distinct(b bool) uint uses alloc:
 if b { pool=str.buf_from("b"); _=pool.len }
 pool=str.buf_from("a"); out=vec.new<str>()
 append(&out,&pool)
 out[0].len
direct_first(out *str,pool *str.Buf) uses alloc:
 *out=pool.as_str()
 pool.push("x")
direct_last(out *str,pool *str.Buf) uses alloc:
 pool.push("x")
 *out=pool.as_str()
before_write() uint uses alloc:
 use pool=str.buf_from("old")
 out=""
 direct_first(&out,&pool)
 out.len
after_write() uint uses alloc:
 use pool=str.buf_from("old")
 out=""
 direct_last(&out,&pool)
 out.len
after_return() uint uses alloc:
 use pool=str.buf_from("old")
 out=""
 direct_last(&out,&pool)
 pool.push("late")
 out.len
"""


def check(binary, path, expected, functions):
    run = subprocess.run(
        [str(binary), "check", "--no-cache", "--json", "--safety-cfg-cutover", str(path)],
        cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
        capture_output=True, text=True, timeout=30,
    )
    data = json.loads(run.stdout)
    rows = check_report(data, run.returncode, require_solver_work=True)
    marker = data["safety_cfg_cutover"]
    assert marker["frontend_ok"] and function_coverage(marker, path, ROOT)[path][2] == functions, marker
    found = [(Path(row["file"]).resolve(), row["code"], row["line"], row["col"]) for row in rows]
    assert found == [(path, *site) for site in expected], (binary, path, found)


def cases():
    yield "optional_text_pushes", OPTIONAL_TEXT, [], 2
    yield "optional_text_table_held", HELD_TEXT_TABLE, [("E132", 9, 2), ("E130", 10, 2)], 2
    yield "optional_text_local_backing", LOCAL_TEXT_BACKING, [("E122", 10, 2)], 2
    yield "global_owned_value", GLOBAL_MOVE, [("E122", 19, 2), ("E122", 26, 2)], 7
    yield "order", ORDER, [("E130", i, 2) for i in (27, 35, 40, 45, 53, 60, 70, 92, 103)], 27
    for name, owner, read, expected in CASES:
        source = SOURCE.format(owner=owner, read=read)
        yield name, source, [(code, len(source.splitlines()), 2) for code in expected], 3
    boolean = dict(decl="", kind="bool", a="true", b="false")
    enum = dict(decl="enum Kind: first_, second_\n", kind="Kind", a=".first_", b=".second_")
    yield "mixed_bool", MIXED.format(**boolean, hold="", read=""), [], 1
    yield "mixed_enum", MIXED.format(**enum, hold="", read=""), [], 1
    held = MIXED.format(**enum, hold=" before=out.as_const_slice()\n", read=" _=before.len\n")
    yield "mixed_held_slice", held, [("E130", 9, 9), ("E130", 11, 2), ("E130", 12, 4)], 1
    getter = "table(p const *vec.Vec<Row>) const []Row: p.as_const_slice()\n"
    relayed = MIXED.format(
        **enum, hold=" alias=out\n before=table(alias)\n", read=" _=before.len\n",
    ).replace("fill(", getter + "fill(")
    yield "mixed_held_relayed_slice", relayed, [
        ("E130", 10, 8), ("E130", 11, 15), ("E130", 13, 2), ("E130", 14, 4),
    ], 2

    # Retaining p in out.a does not turn p into a destination for later writes to out.b.
    yield from direct_field_destinations()


def direct_field_destinations():
    header = """struct Cell: n uint
struct Links: a,b *uint
wire(out *Links,p,q *Cell):
 out.a=&p.n
 out.b=&q.n
relay(out *Links,p,q *Cell): wire(out,p,q)
set(dst **Links,p *Links): *dst=p
replace(out *Links,p,q *Cell,other *Links):
 out.a=&p.n
 out=other
 out.b=&q.n
retarget(out *Links,p,q *Cell,other *Links):
 out.a=&p.n
 set(&out,other)
 out.b=&q.n
redirect(out *Links,p,q *Cell,other *Links):
 out.a=&p.n
 slot=&out
 set(slot,other)
 out.b=&q.n
via_store(out *Links,p,q *Cell,other *Links):
 out.a=&p.n
 slot=&out
 *slot=other
 out.b=&q.n
expose(out *Links,p,q *Cell) *uint:
 out.a=&p.n
 out.b=&q.n
 out.b
struct Outer: child *Links
nested(out *Outer,box *Links,p *Cell):
 out.child=box
 out.child.a=&p.n
run() uint:
 a=0; b=0; c=0; d=0
 out=Links{&a,&b}; other=Links{&c,&d}
 p=Cell{1}; q=Cell{2}
"""
    for name, call, read, stale in (
        ("first", "wire(&out,&p,&q)", "p.n", False),
        ("relay", "relay(&out,&p,&q)", "p.n", False),
        ("sibling", "wire(&out,&p,&q)", "*out.a", False),
        ("second", "wire(&out,&p,&q)", "*out.b", True),
        ("rebound", "replace(&out,&p,&q,&other)", "*other.b", True),
        ("addressed", "retarget(&out,&p,&q,&other)", "*other.b", True),
        ("copied", "redirect(&out,&p,&q,&other)", "*other.b", True),
        ("indirect", "via_store(&out,&p,&q,&other)", "*other.b", True),
        ("through", "o=Outer{&out}; nested(&o,&other,&q)", "*other.a", True),
        ("returned", "x=expose(&out,&p,&q)", "*x", True),
    ):
        source = header + f" {call}\n q=Cell{{3}}\n {read}\n"
        expected = [("E130", len(source.splitlines()), 3)] if stale else []
        yield "destination_" + name, source, expected, 10


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    pair = args.stage0.resolve(), args.selfhost.resolve()
    if pair[0].samefile(pair[1]):
        parser.error("Stage 0 and Selfhost need distinct binaries")
    with tempfile.TemporaryDirectory(prefix="scfg_retained_vector_") as tmp:
        fixtures = list(cases())
        for name, source, expected, functions in fixtures:
            path = (Path(tmp) / f"{name}.qq").resolve()
            path.write_text(source, encoding="utf-8")
            for binary in pair:
                check(binary, path, expected, functions)
    print(f"PASS {len(fixtures)} paired retained-vector store cases")


if __name__ == "__main__":
    main()
