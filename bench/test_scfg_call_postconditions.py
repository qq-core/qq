#!/usr/bin/env python3
"""Check that call outputs bind fresh views and retain their invalidation."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from safety_cfg_cutover import ROOT, check_report, function_coverage, signature
from scfg_test_args import matching_results, parse_compilers


TOML_FRESH = r'''import std/str
import std/toml
import std/vec
main() int uses alloc:
 pool=str.buf_new()
 table=vec.new<toml.Kv>()
 toml.parse_inline_table("{ a = 1 }",&table,&pool) !badtoml: return 1
 if table.len!=1: return 2
 if table.get(0).key!="a" || table.get(0).val!="1": return 3
 ap=str.buf_new()
 array=vec.new<str>()
 toml.parse_str_array("[\"\\t\", 'raw']",&array,&ap) !badtoml: return 4
 if array.len!=2 || array.get(0)!="\t" || array.get(1)!="raw": return 5
 0
'''

TOML_SCOPED_FRESH = '''import std/str
import std/toml
import std/vec
main() int uses alloc:
 for raw in ["{ k = 1 }", "{ k = 2 }"]:
  pool=str.buf_with_cap(1)
  start=pool.len
  if pool.len>=pool.cap: return 3
  table=vec.new<toml.Kv>()
  toml.parse_inline_table(raw,&table,&pool) !badtoml: return 2
  if table.get(0).key!="k"||pool.len<=start: return 1
 0
'''


TOML_DISCARDED_FRESH = '''import std/toml
main() int uses alloc:
 pool=str.buf_new()
 table=vec.new<toml.Kv>()
 _=toml.parse_inline_table("{ k = 1 }",&table,&pool) !badtoml: return 2
 if table.get(0).key!="k": return 1
 0
'''


TOML_SHADOWED_FRESH = '''import std/toml
main() int uses alloc:
 pool=str.buf_from("outer")
 if pool.len!=5: return 3
 pool str.Buf = str.buf_new()
 table=vec.new<toml.Kv>()
 _=toml.parse_inline_table("{k=1}",&table,&pool) !badtoml: return 2
 if table.get(0).key!="k": return 1
 0
'''


TOML_REUSED = r'''import std/toml
main() int uses alloc:
 pool=str.buf_with_cap(1)
 strings=vec.new<str>()
 rows=vec.new<toml.Kv>()
 toml.parse_str_array("[\"\\n\"]",&strings,&pool) !badtoml: return 2
 if strings[0]!="\n": return 3
 toml.parse_inline_table("{ k = \"z\\n\" }",&rows,&pool) !badtoml: return 4
 if rows[0].key!="k": return 5
 0
'''

TOML_REUSED_EARLIER = TOML_REUSED.replace('rows[0].key!="k"', r'strings[0]!="\n"')
TOML_REUSED_LATER = TOML_REUSED.replace(' if rows[0].key', ' pool.push("later")\n if rows[0].key')


# A generated close can reach a callback even when the callback carries no arguments.
EARLIER_CLEANUP_CALLBACK = '''import std/str
import std/vec
one() int: 1
two() int: 2
select(flag bool) Fn() int: if flag: one else: two
struct Cleanup: flag bool
Cleanup.close():
 pick=select(flag)
 _=pick()
struct Wrapper: child Cleanup
run_cleanup(flag bool):
 wrapper=Wrapper{child=Cleanup{=flag}}
 _=wrapper.child.flag
publish_after_callback(out *vec.Vec<str>,pool *str.Buf,flag bool) uses alloc:
 run_cleanup(flag)
 pool.push("x")
 out.push(pool.as_str())
publish(out *vec.Vec<str>,pool *str.Buf) uses alloc:
 pool.push("y")
 out.push(pool.as_str())
probe(flag bool) int uses alloc:
 pool=str.buf_with_cap(64)
 first=vec.new<str>()
 second=vec.new<str>()
 publish_after_callback(&first,&pool,flag)
 publish(&second,&pool)
 second[0].len as int
'''

EARLIER_DIRECT_CLEANUP = EARLIER_CLEANUP_CALLBACK.replace(" pick=select(flag)\n _=pick()", " _=one()")


EARLIER_LAYOUT_QUERY = '''import std/str
import std/vec
publish(out *vec.Vec<str>,pool *str.Buf,layout bool) uses alloc:
 if layout:
  _=sizeof(uint)
  _=alignof(uint)
 pool.push("x")
 out.push(pool.as_str())

read(layout bool) int uses alloc:
 pool=str.buf_with_cap(64)
 first=vec.new<str>()
 second=vec.new<str>()
 publish(&first,&pool,layout)
 publish(&second,&pool,false)
 second[0].len as int
'''


EARLIER_DIRECT_LAMBDA = EARLIER_LAYOUT_QUERY.replace(
    "  _=sizeof(uint)\n", "  _=(|n uint| n+1)(sizeof(uint))\n",
)


EARLIER_NAMED = EARLIER_LAYOUT_QUERY.replace(
    "layout bool) uses alloc:", "layout bool=false) uses alloc:", 1,
).replace("publish(&first,&pool,layout)", "publish(layout=layout,pool=&pool,out=&first)")
EARLIER_DEFAULT = EARLIER_NAMED.replace("layout=layout,pool=&pool", "pool=&pool")


ALIASED_OUTPUT = '''import std/str
import std/vec
append(out *vec.Vec<str>,pool *str.Buf) uses alloc:
 pool.push("x")
 out.push(pool.as_str())

main() int uses alloc:
 pool=str.buf_with_cap(1)
 first=vec.new<str>()
 append(&first,&pool)
 if first[0]!="x": return 1
 alias=&first
 append(alias,&pool)
 if first[0]!="x": return 2
 0
'''


SAME_OUTPUT = ALIASED_OUTPUT.replace(" alias=&first\n append(alias,&pool)", " append(&first,&pool)")


TOML_EARLIER = '''import std/str
import std/toml
import std/vec
read() byte uses alloc:
 pool=str.buf_from("prior")
 old=pool.as_str()
 table=vec.new<toml.Kv>()
 toml.parse_inline_table("{ a = 1 }",&table,&pool) !badtoml: return 0
 old[0]
'''

TOML_LATER = r'''import std/str
import std/toml
import std/vec
read() byte uses alloc:
 pool=str.buf_new()
 array=vec.new<str>()
 toml.parse_str_array("[\"\\t\"]",&array,&pool) !badtoml: return 0
 pool.push("later")
 array.get(0)[0]
'''


def returned_pointers():
    prefix = """struct Buffer: data uint[2]
struct Link: target *Buffer
struct Result: tag uint, target *Buffer
refresh(tag uint,target *Buffer) Result:
 target.data=[tag,4]
 Result{=tag =target}
"""
    reader = "read(link *Link) uint:\n"
    call = " result=refresh(target=link.target,tag=3)\n"
    read = " result.target.data[0]\n"
    start = prefix + reader
    yield "returned_field", start + call + read, []
    nested = prefix.replace("struct Link:", "struct Link: inner Inner\nstruct Inner:")
    yield "returned_nested_field", nested + reader + call.replace("link.target", "link.inner.target") + read, []
    yield "prior_slice", start + " keep=link.target.data[:]\n" + call + " keep[0]\n", [("E130", 10, 2)]
    saved = start + call + " keep=result.target.data[:]\n"
    for name, target in (("result", "result.target"), ("input", "link.target")):
        yield "later_write_" + name, saved + f" {target}.data=[5,6]\n keep[0]\n", [("E130", 11, 2)]
    yield "later_copy", saved + " copy=result\n copy.target.data=[5,6]\n keep[0]\n", [("E130", 12, 2)]
    bare = start.replace(") Result:", ") *Buffer:").replace("Result{=tag =target}", "target") + call
    yield "returned_pointer", bare + " result.data[0]\n", []
    yield "later_pointer", bare + " keep=result.data[:]\n result.data=[5,6]\n keep[0]\n", [("E130", 11, 2)]
    # A different argument may have invalidated the pointer before the call.
    touch = "touch(link *Link) uint:\n link.target.data=[7,8]\n 1\n"
    yield "argument_write", prefix + touch + reader + call.replace("tag=3", "tag=touch(link)") + read, [
        ("E130", 11, 2), ("E130", 12, 2), ("E132", 11, 9)]


def local_dual_source():
    yield "toml_local_output", """import std/toml
count(raw str) uint uses alloc:
 use vals=vec.new<str>()
 use scratch=str.buf_new()
 toml.parse_str_array(raw,&vals,&scratch) !_ { return 0 }
 vals.len
""", []
    fill = """fill(raw str,out *Vec<str>,scratch *Buf) uses alloc:
 out.push(raw)
 out.push(scratch.as_str())
"""
    local = fill + """read(raw str) uint uses alloc:
 use vals=vec.new<str>()
 use scratch=str.buf_from("text")
 fill(raw,&vals,&scratch)
"""
    yield "local_output", local + " vals[1].len\n", []
    yield "local_output_stale", local + " scratch.clear()\n vals[1].len\n", [("E130", 9, 2)]
    yield "external_output", fill + """write(raw str,out *Vec<str>) uses alloc:
 use scratch=str.buf_from("text")
 fill(raw,out,&scratch)
""", [("E122", 6, 2)]
    yield "publish_output", local.replace("read(raw str) uint", "write(raw str,out *Vec<str>)") + (
        " out.push(vals[1])\n"
    ), [("E122", 8, 2)]

    table = """import std/toml
read(raw str) uint uses alloc:
 use fields=vec.new<toml.Kv>()
 use pool=str.buf_new()
 toml.parse_inline_table(raw,&fields,&pool) !_ { return 0 }
"""
    yield "local_string_record", table + " fields[0].val.len\n", []
    yield "stale_string_record", table + " pool.clear()\n fields[0].val.len\n", [("E130", 7, 2)]
    prefix = "struct Box: values Vec<str>\n"
    writer = local.replace("read(raw str) uint", "write(raw str,dst *Box)")
    yield "publish_field", prefix + writer + " dst.values.push(vals[1])\n", [("E122", 9, 2)]
    alias = """struct Alias: slot *Vec<str>
ref(dst *Box) Alias: Alias{slot=&dst.values}
"""
    yield "publish_pointer_field", prefix + alias + writer + (
        " ref_out=ref(dst)\n ref_out.slot.push(vals[1])\n"
    ), [("E122", 12, 2)]
    yield "publish_choice", prefix + "struct Part: data Buf\n" + writer + (
        ' use alt=Part{data=str.buf_from("a")}\n'
        " first=alt.data.as_str()\n dst.values.push(if raw.len==1: first else: vals[1])\n"
    ), [("E122", 12, 2)]
    yield "local_nested_output", prefix + "struct Outer: id str,inner Box\n" + local + (
        " out=Outer{id=raw}\n out.inner.values.push(vals[1])\n out.inner.values.len\n"
    ), []


def addressed_vectors():
    yield from local_dual_source()
    prefix = '''import std/vec
struct Item: data uint[2]
struct Work: item *Item, out Vec<uint>, spare Vec<uint>
append(out *Vec<uint>) uses alloc: out.push(9)
'''
    body = " work=Work{item,vec.from<uint>([7]),vec.from<uint>([11])}\n"
    reader = "read(item *Item) uint uses alloc:\n" + body
    scalar = prefix + reader
    append = " append(&work.out)\n"
    yield "vector_field_sibling", scalar + append + " work.item.data[0]+work.out.len\n", []
    yield "vector_field_sibling_view", (
        scalar + " values=work.spare.as_const_slice()\n" + append + " values[0]+work.item.data[1]\n"
    ), []
    for name, borrow, read, col in (
        ("slice", "work.out.as_const_slice()", "loan[0]", 2),
        ("address", "work.out.ref(0)", "*loan", 3),
    ):
        yield "vector_field_stale_" + name, scalar + f" loan={borrow}\n" + append + f" {read}\n", [("E130", 9, col)]
    escape = prefix + "read(item *Item) const []uint uses alloc:\n" + body
    yield "vector_field_escape", escape + append + " work.out.as_const_slice()\n", [("E122", 5, 1)]
    pair = prefix + '''append_both(a,b *Vec<uint>) uses alloc:
 a.push(9)
 b.push(12)
''' + reader
    yield "vector_field_second_write", (
        pair + " values=work.spare.as_const_slice()\n append_both(&work.out,&work.spare)\n values[0]\n"
    ), [("E130", 12, 2)]
    call = prefix + '''append_read(out *Vec<uint>,values const []uint) uint uses alloc:
 out.push(9)
 values[0]
''' + reader
    for field, expected in (("spare", []), ("out", [("E132", 10, 2)])):
        yield "vector_field_call_" + field, call + f" append_read(&work.out,work.{field}.as_const_slice())\n", expected
    for index in (31, 64):
        padding = ",".join(f"p{i}" for i in range(index - 1))
        wide = prefix.replace("out Vec<uint>", f"{padding} uint, out Vec<uint>")
        wide += "read(item *Item) uint uses alloc:\n"
        wide += " work=Work{=item out=vec.from<uint>([7]) spare=vec.from<uint>([11])}\n"
        for field in ("spare", "out"):
            text = wide + f" loan=work.{field}.as_const_slice()\n" + append + " loan[0]+work.item.data[1]\n"
            expected = [("E130", 9, 2)] if field == "out" else []
            yield f"vector_field_{index}_{field}", text, expected


def report(binary, source):
    run = subprocess.run(
        [str(binary), "check", "--no-cache", "--json", "--safety-cfg-cutover", str(source)],
        cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
        capture_output=True, text=True, timeout=60,
    )
    try:
        data = json.loads(run.stdout)
    except json.JSONDecodeError as error:
        raise AssertionError((binary, source, run.returncode, run.stdout[-1000:], run.stderr[-1000:])) from error
    rows = check_report(data, run.returncode, require_solver_work=True)
    marker = data["safety_cfg_cutover"]
    if not marker["frontend_ok"]:
        raise AssertionError((binary, source.name, rows[:4]))
    if function_coverage(marker, source, ROOT)[source.resolve()][2] <= 0:
        raise AssertionError((binary, source.name, "no functions checked"))
    return rows


def check_pair(pair, source, directory, expected):
    rows = [report(binary, source) for binary in pair]
    if not matching_results([signature(report, directory) for report in rows]):
        raise AssertionError((source.name, [report[:4] for report in rows]))
    left = rows[0]
    got = sorted((row["code"], row["line"], row["col"]) for row in left)
    if any(Path(row["file"]).resolve() != source.resolve() for row in left):
        raise AssertionError((source.name, left[:4]))
    if got != expected:
        raise AssertionError((source.name, got[:8], expected))


def scalar_vector_parameter(pair, directory):
    declarations = """import std/vec
import std/str
struct Outer: v *Vec<uint>
struct Pair: left,right Vec<uint>
struct Custom: ptr *uint,len,cap uint
Custom.push(x uint): *ptr=x
Custom.close(): len=0
size(o Outer) uint: o.v.len
append(v *Vec<uint>) uses alloc: v.push(1)
relay(v *Vec<uint>) uses alloc: append(v)
finish(v *Vec<uint>) uses alloc:
 v.push(1)
 v.close()
reserve(v *Vec<uint>) uses alloc: v.reserve(16)
retarget(v,w *Vec<uint>,b bool) uses alloc:
 if b { v=w }
 v.push(1)
addressed(v *Vec<uint>) uses alloc:
 _=&v
 v.push(1)
custom(v *Custom): v.push(1)
text(v *Vec<str>) uses alloc: v.push("x")
buf(v *str.Buf) uses alloc: v.push("x")
"""
    vector = "v *Vec<uint>"
    pair_param = "t *Pair"
    either = "v,w *Vec<uint>,b bool"
    cases = [
        ("record", vector, ["o=Outer{v}"], "append(v)", "size(o)", 0),
        ("forward", vector, ["p=v"], "relay(v)", "p.len", 0),
        ("projected", pair_param, ["p=&t.left"], "append(&t.left)", "p.len", 2),
        ("sibling", pair_param, ["p=t.right.as_slice()"], "append(&t.left)", "p.len", 0),
        ("projected_backing", pair_param, ["p=t.left.as_slice()"], "append(&t.left)", "p.len", 2),
        ("finished", vector, ["p=v"], "finish(v)", "p.len", 2),
        ("reserved", vector, ["p=v"], "reserve(v)", "p.len", 2),
        ("rebound", either, ["p=w.as_slice()"], "retarget(v,w,b)", "p.len", 2),
        ("addressed", vector, ["p=v"], "addressed(v)", "p.len", 2),
        ("custom", "v *Custom", ["p=v"], "custom(v)", "p.len", 2),
        ("element_view", "v *Vec<str>", ["p=v"], "text(v)", "p.len", 2),
        ("buffer", "v *str.Buf", ["p=v"], "buf(v)", "p.len", 2),
    ]
    views = (
        ("pointer", "{v}.ptr", "*p", 3),
        ("reference", "{v}.ref(0)", "*p", 3),
        ("index", "&{v}[0]", "*p", 3),
        ("slice", "{v}.as_slice()", "p.len", 2),
        ("pointer_address", "&{v}.ptr", "*(*p)", 5),
        ("length_address", "&{v}.len", "*p", 3),
        ("capacity_address", "&{v}.cap", "*p", 3),
    )
    for prefix, place, before in (("direct", "v", []), ("wrapped", "o.v", ["o=Outer{v}"])):
        for name, borrow, read, col in views:
            cases.append((f"{prefix}_{name}", vector, [*before, "p=" + borrow.format(v=place)],
                          "append(v)", read, col))
    lines = declarations.splitlines()
    expected = []
    for name, params, before, call, read, col in cases:
        lines.append(f"probe_{name}({params}) uint uses alloc mem:")
        lines.extend(f" {statement}" for statement in (*before, call, read))
        if col:
            expected.append(("E130", len(lines), col))
    source = directory / "scalar_vector_parameter.qq"
    source.write_text("\n".join(lines) + "\n", encoding="utf-8")
    check_pair(pair, source, directory, expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    pair, mode = parse_compilers(parser)
    probes = (
        ("toml_fresh", TOML_FRESH, []),
        ("toml_scoped_fresh", TOML_SCOPED_FRESH, []),
        ("toml_discarded_fresh", TOML_DISCARDED_FRESH, []),
        ("toml_shadowed_fresh", TOML_SHADOWED_FRESH, []),
        ("toml_earlier", TOML_EARLIER, [("E130", 9, 2)]),
        ("toml_reused", TOML_REUSED, []),
        ("toml_reused_earlier", TOML_REUSED_EARLIER, [("E130", 9, 5)]),
        ("toml_reused_later", TOML_REUSED_LATER, [("E130", 10, 5)]),
        ("earlier_cleanup_callback", EARLIER_CLEANUP_CALLBACK, [("E130", 27, 2)]),
        ("earlier_direct_cleanup", EARLIER_DIRECT_CLEANUP, []),
        ("earlier_layout_query", EARLIER_LAYOUT_QUERY, []),
        ("earlier_direct_lambda", EARLIER_DIRECT_LAMBDA, [("E130", 16, 2)]),
        ("earlier_named", EARLIER_NAMED, []),
        ("earlier_default", EARLIER_DEFAULT, [("E130", 16, 2)]),
        *returned_pointers(),
        ("aliased_output", ALIASED_OUTPUT, [("E130", 14, 5), ("E132", 13, 2)]),
        ("same_output", SAME_OUTPUT, [("E130", 13, 5), ("E132", 12, 2)]),
        ("toml_later", TOML_LATER, [("E130", 9, 2)]),
    )
    with tempfile.TemporaryDirectory(prefix="qq_scfg_call_postconditions_") as tmp:
        directory = Path(tmp)
        for name, text, expected in (*probes, *addressed_vectors()):
            source = directory / f"{name}.qq"
            source.write_text(text, encoding="utf-8")
            check_pair(pair, source, directory, expected)
        check_pair(pair, ROOT / "std/toml.qq", directory, [])
        check_pair(pair, ROOT / "tests/qq/toml_scalar.qq", directory, [])
        scalar_vector_parameter(pair, directory)
    print(f"PASS {mode} SCFG call output freshness and invalidation checks")


if __name__ == "__main__":
    main()
