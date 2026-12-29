#!/usr/bin/env python3
"""Check open interface parameters and known inline vtable dispatch."""
import argparse
from collections import Counter
import tempfile
from pathlib import Path

from safety_cfg_parity import compare, run

ROOT = Path(__file__).resolve().parents[1]


def cases():
    iface = """iface Worker:
 act(b *str.Buf) uint uses mem
struct Reader: n uint
Reader.act(b *str.Buf) uint uses mem: b.len + n
"""
    yield "parameter", ("E122", "E130"), f"""import std/str
{iface}f(w Worker) uint uses alloc:
 b=str.buf_from("parameter")
 view=b.as_str()
 _=w.act(&b)
 view.len
"""
    yield "parameter_alias", ("E122", "E130"), f"""import std/str
{iface}f(w Worker) uint uses alloc:
 b=str.buf_from("alias")
 view=b.as_str()
 copy=w
 _=copy.act(&b)
 view.len
"""
    yield "mixed_branch", ("E122", "E130"), f"""import std/str
{iface}f(flag bool, w Worker) uint uses alloc:
 b=str.buf_from("branch")
 view=b.as_str()
 r=Reader{{1}}
 worker Worker=if flag: (&r as Worker) else: w
 _=worker.act(&b)
 view.len
"""
    yield "boxed_receiver", (), f"""import std/str
{iface}struct Writer: n uint
Writer.act(b *str.Buf) uint uses mem:
 b.push("x")
 b.len + n
f() uint uses alloc:
 b=str.buf_from("boxed")
 view=b.as_str()
 r=Reader{{1}}
 _=(&r as Worker).act(&b)
 view.len
"""
    yield "open_callback", ("E130",), """import std/str
iface Runner:
 run(cb Fn() uint uses alloc) uint uses alloc
struct LocalRunner: n uint
LocalRunner.run(cb Fn() uint uses alloc) uint uses alloc: cb()
f(r Runner) uint uses alloc:
 b=str.buf_from("callback")
 view=b.as_str()
 _=r.run(|| { b.push("x"); 0 })
 view.len
"""


def readonly_text_record():
    row = "mut count=0\nstruct Row: name str\n"
    compare = row + """compare(cb Fn(const *Row) uint) uint:
 r=Row{"x"}
 cb(&r)
"""
    inline = "inline() uint: compare(|r| r.name.len)\n"
    yield "text_record_inline", True, (), compare + inline
    opaque = compare + inline + "width(r const *Row) uint: r.name.len\n"
    yield "text_record_opaque_target", True, ("E122",), opaque + "read() uint: compare(|r| width(r))\n"
    yield "text_record_opaque_elif", True, ("E122",), opaque + """read() uint:
 compare(|r| { if r.name.len>1: 1 elif r.name.len==1: width(r) else: 0 })
"""
    yield "text_record_unknown_target", False, ("E122",), compare
    yield "text_record_mixed", False, ("E122",), row + """compare(cb Fn(const *Row,*uint) uint,p *uint) uint:
 r=Row{"x"}
 cb(&r,p)
read(p *uint) uint: compare(|r,n| r.name.len+*n,p)
"""
    yield "text_record_slice", True, (), row + """visit(cb Fn(const []Row) uint) uint:
 rows Row[1]=[Row{"x"}]
 cb(rows[..])
read() uint: visit(|rows| rows[0].name.len)
"""
    sort = "import std/str\nimport std/vec\n" + row + """sort_rows() uses alloc:
 use rows=vec.new<Row>()
 rows.push(Row{"z"})
 rows.push(Row{"a"})
"""
    yield "text_record_sort", True, (), sort + " rows.sort_by(|a,b| str.cmp(a.name,b.name))\n"
    yield "text_record_sort_block", True, (), sort + """ rows.sort_by(|a,b| { order=str.cmp(a.name,b.name)
  if order<0: -1 elif order>0: 1 else: 0
 })
"""
    visit = row + """visit(cb Fn(const *Row)):
 bytes byte[1]=[65]
 r=Row{bytes as str}
 cb(&r)
"""
    yield "text_record_void", True, (), visit + """read() uint:
 n uint=0
 visit(|r| { n+=r.name.len })
 n
"""
    yield "text_record_retain", False, ("E122",), visit + "keep(out *str): visit(|r| { *out=r.name })\n"
    extract = visit.replace("visit(cb Fn(const *Row)):", "extract(cb Fn(const *Row) str) str:")
    yield "text_record_return", False, ("E122",), extract + "read() str: extract(|r| r.name)\n"
    publish = compare.replace("mut count=0", 'mut saved=""').replace(
        "Fn(const *Row) uint) uint:", "Fn(const *Row) uint uses state) uint uses state:"
    ).replace('r=Row{"x"}', 'bytes byte[1]=[65]\n r=Row{bytes as str}')
    yield "text_record_publish", False, ("E122",), publish + """read() uint uses state:
 compare(|r| { saved=r.name; r.name.len })
"""


def scalar_globals():
    walk = """mut count=0
walk(visit Fn(str) bool) bool:
 bytes byte[1]=[65]
 name=bytes as str
 visit(name)
"""
    reader = "read() bool: walk(|s| s.len>0)\n"
    yield "scalar_reader", True, (), walk + reader
    yield "deferred_capture", False, ("E122",), walk + """write(out *str) bool: walk(|s| { save(out,s); true })
save(out *str,s str): defer { *out=s }
"""
    yield "scalar_comparator", True, (), """mut count=0
compare(x const *half, cmp Fn(const *half,const *half) int) int: cmp(x,x)
check() int:
 x half=1
 compare(&x,|a,b| (*a as int)-(*b as int))
"""
    for name, helper, expected in (
        ("text_value", "text.len as int", ()),
        ("text_byte", "text[0] as int", ()),
        ("text_address", "(&text[0]) as int", ("E122",)),
        ("text_pointer", "trust { text.ptr as int }", ("E122",)),
    ):
        yield name, True, expected, f"""mut counter uint
struct Item: n uint
cmp_str(text,other str) int: {helper}
Item.measure(cb Fn(const *uint) int): _=cb(&n)
Item.label(s str): measure(|p| cmp_str(s,"a")+(*p as int))
read():
 item=Item{{3}}
 item.label("hello")
"""
    yield "text_sibling_conversion", True, ("E122",), """mut count uint
struct Row: data byte[1]
walk(visit Fn(const *Row) bool) bool { row=Row{[65]}; visit(&row) }
measure(s str) uint: s.len
bits(s str) uint: (&s[0]) as uint
read(tag str) uint { saved=0; _=walk(|r| { defer { saved=bits(r.data) }; measure(tag)>0 }); saved }
"""
    yield "captured_limit", True, (), walk + "read(limit uint) bool: walk(|s| s.len<=limit)\n"
    yield "captured_comparator", True, (), """mut count=0
struct Entry: off,len uint
compare(cb Fn(const *Entry) uint) uint:
 row=Entry{0,1}
 cb(&row)
read(names str,start uint) uint: compare(|e| names[start+e.off..start+e.off+e.len].len)
"""
    yield "owned_record", True, (), """import std/str
mut count=0
struct Entry: name str.Buf
Entry.close() uses alloc: name.close()
compare(cb Fn(const *Entry) uint) uint uses alloc:
 row=Entry{str.buf_from("a")}
 cb(&row)
read() uint uses alloc: compare(|e| e.name.as_str().len)
"""
    yield "captured_slice", True, (), """mut count=0
walk(cb Fn(const []byte) uint) uint:
 data byte[2]=[1,2]
 cb(data[..])
read(offset uint) uint: walk(|v| v.len+offset)
"""
    yield "owned_forward", True, (), walk + """struct Row: n uint
forward(cb Fn(Row) bool) bool: walk(|s| cb(Row{s.len}))
"""
    allocated = walk.replace("bool) bool:", "bool uses alloc) bool uses alloc:")
    yield "owned_buffer", True, (), "import std/str\n" + allocated + """read() bool uses alloc:
 pool=str.buf_from("")
 walk(|s| { pool.push(s); true })
"""
    for name, store in (("rebind", "kept=|| s.len>0"), ("deferred_rebind", "defer { kept=|| s.len>0 }")):
        yield name, False, ("E122",), walk + f"""f(kept Fn() bool) bool:
 _=walk(|s| {{ {store}; true }})
 kept()
"""
    yield "callback_result", False, ("E122",), walk + """save(out *str,s str) bool:
 defer { *out=s }
 true
write(dst Fn() *str) bool: walk(|s| save(dst(),s))
"""
    yield "captured_field", False, ("E130",), """struct Row: x const *uint
apply(x const *Row,cb Fn(const *Row) uint) uint:
 v=x.x
 _=cb(x)
 *v
f() uint:
 n uint=1
 r=Row{&n}
 cb Fn(const *Row) uint=|a| { n++; *a.x }
 apply(&r,cb)
"""
    yield "deferred_view", False, ("E122",), """mut count=0
struct Row: n byte
walk(cb Fn(const *Row) bool) bool:
 row=Row{65}
 cb(&row)
view(q const *Row) str: trust { (&q.n)[..1] as str }
f() uint:
 kept=""
 _=walk(|p| { defer { kept=view(p) }; true })
 kept.len
"""
    yield "counter", True, (), walk + """read() uint:
 n=0
 _=walk(|s| { n+=s.len; true })
 n
"""
    for name, value in (("address", "p as uint"), ("via_helper", "bits(p)")):
        yield name, True, ("E122",), f"""mut count=0
walk(visit Fn(const *uint) bool) bool:
 n uint=1
 visit(&n)
bits(p const *uint) uint: p as uint
read() uint:
 saved=0
 _=walk(|p| {{ defer {{ saved={value} }}; true }})
 saved
"""
    yield "import_reader", True, (), "import std/fs\nmut spare uint\ncount() uint: 0\n"
    local = walk.removeprefix("mut count=0\n")
    save = "retain(dst *str) bool: walk(|s| { *dst=s; true })\n"
    yield "captured_output", False, ("E122",), local + save
    yield "captured_output_copy", False, ("E122",), local.replace(" visit(name)", " cb=visit\n cb(name)") + save
    mixed = """walk(visit Fn(str) bool,flag bool) bool:
 lower=0
 cb=visit
 if flag: cb=|s| s.len>lower
 bytes byte[1]=[65]
 cb(bytes as str)
write(out *str) bool: walk(|s| { *out=s; true },false)
"""
    yield "captured_output_join", False, ("E122",), mixed
    direct = "cb=visit\n if flag: cb=|s| s.len>lower"
    reverse = mixed.replace(direct, "cb Fn(str) bool=|s| s.len>lower\n if flag: cb=visit")
    yield "captured_output_reverse", False, ("E122",), reverse.replace("false)", "true)")
    choose = """choose(f Fn(str) bool,b bool) Fn(str) bool:
 if b: return |s| s.len>0
 f
"""
    returned = mixed.replace("lower=0\n " + direct, "cb=choose(visit,flag)")
    yield "captured_output_returned", False, ("E122",), choose + returned
    yield "captured_output_rebound", True, ("E122",), """walk(visit Fn(str) bool) bool:
 limit=0
 cb Fn(str) bool=|s| s.len>limit
 set Fn() bool=|| { cb=visit; true }
 _=set()
 bytes byte[1]=[65]
 cb(bytes as str)
write(out *str) bool: walk(|s| { *out=s; true })
"""
    yield "captured_output_forward", False, ("E122",), """observe(cb Fn(const *uint) int) int:
 n uint=1
 cb(&n)
save(out *?const *uint,p const *uint): *out=p
retain(out *?const *uint) int: observe(|p| { save(out,p); 0 })
"""
    yield "captured_output_buffer", False, ("E122",), """import std/str
struct Row: text str.Buf
Row.view() str: text.as_str()
Row.close() uses alloc: text.close()
visit(f Fn(const *Row) void) uses alloc:
 row = Row{text=str.buf_from("row")}
 f(&row)
read() str uses alloc:
 view = ""
 visit(|r| { view = r.view() })
 view
"""
    yield "captured_output_second", False, ("E122",), """observe(cb Fn(const *uint,const *uint) int) int:
 n uint=1
 m uint=2
 cb(&n,&m)
retain(out *?const *uint) int: observe(|_,p| { *out=p; 0 })
"""
    pair = """observe(cb Fn(str,str) int) int:
 bytes byte[1]=[65]
 cb(bytes as str,"x")
retain(out *str) int: observe(|_,x| { *out=x; 0 })
"""
    yield "captured_output_other", True, (), pair
    yield "captured_output_local", False, ("E122",), pair.replace('bytes as str,"x"', '"x",bytes as str')
    fields = """struct Pair: x,y str
visit_one(visit Fn(const *Pair) bool) bool:
 bytes byte[1]=[65]
 item=Pair{bytes as str,"ok"}
 visit(&item)
retain(dst *str) bool: visit_one(|p| { *dst=p.y; true })
"""
    yield "captured_field_literal", False, (), fields
    yield "captured_field_local", False, ("E122",), fields.replace('bytes as str,"ok"', '"ok",bytes as str')
    named = fields.replace('bytes as str,"ok"', 'y="ok" x=bytes as str')
    yield "captured_field_named", False, (), named
    changed = named.replace(' visit(&item)', ' item.y=bytes as str\n visit(&item)')
    yield "captured_field_changed", False, ("E122",), changed
    typed = fields.replace("item=Pair", "item Pair=Pair").replace("&item)", "&item as const *Pair)")
    yield "captured_field_typed", False, (), typed
    yield "captured_field_address", False, ("E122",), fields.replace("dst *str", "dst *?const *str").replace(
        "*dst=p.y", "*dst=&p.y"
    )
    helper = "replace(p *Pair,x str): p.y=x\n" + fields.replace(
        " visit(&item)", " replace(&item,bytes as str)\n visit(&item)"
    )
    yield "captured_field_helper", False, ("E122",), helper
    yield "copied_output", False, ("E122",), """keep(dst *?const *uint):
 n uint=1
 out=dst
 cb Fn(const *uint)=|p| { *out=p }
 cb(&n)
"""
    yield "copied_field_output", False, ("E122",), """struct Pair: x,y str
field(dst *str):
 bytes byte[1]=[65]
 out=dst
 cb Fn(const *Pair)=|p| { *out=p.y }
 item=Pair{"ok",bytes as str}
 cb(&item)
"""
    yield "captured_same_frame", True, (), """observe() uint:
 n=1
 saved ?const *uint=none
 cb Fn(const *uint)=|p| { saved=p }
 cb(&n)
 if p=saved: *p else: 0
"""
    yield "captured_join_local", True, (), """observe(flag bool) uint:
 n=1
 saved ?const *uint=none
 also ?const *uint=none
 cb Fn(const *uint)=|p| { saved=p }
 if flag: cb=|p| { also=p }
 cb(&n)
 if p=saved: *p else: 0
"""
    yield from scalar_lookups()
    yield from literal_readers()
    yield from input_row()
    yield "unknown_target", False, ("E122",), walk
    yield "reference_global", True, ("E122",), 'mut saved=""\n' + walk + reader
    for effect in ("mem", "state"):
        call = walk.replace("bool) bool:", f"bool uses {effect}) bool uses {effect}:")
        yield effect, True, ("E122",), call + reader.replace("bool:", f"bool uses {effect}:")
    yield "capture_store", False, ("E122",), walk + reader + """write(out *str) bool: walk(|s| { save(out,s); true })
save(out *str,s str): *out=s
"""
    yield "forwarded", True, ("E122",), walk + """forward(cb Fn(str) bool) bool: walk(|s| cb(s))
"""


def scalar_lookups():
    base = """import std/str
mut counter uint
struct Table: names str[2],ids uint[2]
compare(f Fn(const *uint,const *uint) int) int:
 x=0; y=1
 f(&x,&y)
name(t const *Table,n uint) str { i=t.ids[n]; if i<2: t.names[i] else: "" }
read(t const *Table) int: compare(|a,b| str.cmp(LHS,t.names[*b]))
"""
    for kind, lhs, expected in (
        ("index", "t.names[*a]", ()),
        ("call", "name(t,*a)", ()),
        ("address", "name(t,(a as uint)&1)", ("E122",)),
    ):
        yield "scalar_lookup_" + kind, True, expected, base.replace("LHS", lhs)
    simple = base.replace("LHS", "name(t,*a)").replace("str.cmp", "diff")
    yield "lookup_lengths", True, (), simple + "diff(a,b str) int: (a.len as int)-(b.len as int)\n"
    yield "lookup_bits", True, ("E122",), simple + "diff(a,b str) int: (&a[0]) as int\n"
    indirect = base.replace("n uint) str", "n const *uint) str").replace("ids[n]", "ids[*n]")
    yield "pointer_lookup", True, ("E122",), indirect.replace("LHS", "name(t,a)")
    keep = base.replace("LHS", "name(t,*a)") + """save(out *?const *uint) int:
 compare(|a,b| { defer { *out=a }; 0 })
"""
    yield "lookup_store", False, ("E122",), keep


def input_row():
    rows = """struct Reader: src str,pos uint
struct Row: src str
Reader.next(out *Row) bool { if pos>=src.len: return false; out.src=src; pos++; true }
read(src str,f Fn(const *Row) void):
 r=Reader{src}; row=Row{}
 while r.next(&row): f(&row as const *Row)
"""
    observe = """Row.width() uint: src.len
Row.value() str: src
check() uint:
 seen=0
 read("abc",|row| { if row.width()!=0: seen+=row.value().len })
 seen
"""
    yield "input_row", True, (), rows + observe
    keep = """test "stored row":
 saved ?const *Row=none
 read("abc",|row| { saved=row })
 assert(saved!=none)
"""
    yield "input_row_nonloop", False, ("E122",), rows.replace("while r.next", "if r.next") + keep
    yield "input_row_nostore", False, ("E122",), rows.replace("out.src=src; ", "") + keep
    change = 'Row.replace() { defer { src="" } }\n'
    mutating = observe.replace("uint: src.len", "uint { replace(); src.len }")
    yield "input_row_deferred_method", False, ("E130",), rows + change + mutating
    returned = """make() str:
 a byte[1]=[65]
 saved=""
 read(a as str,|row| { defer {saved=row.src} })
 saved
"""
    yield "input_row_defer", False, ("E130",), rows + observe + returned
    relay = """relay(s str,to Fn(str) void): to(s)
save(dst *str,s str): *dst=s
"""
    indirect = returned.replace("defer {saved=row.src}", "relay(row.src,|s| { save(&saved,s) })")
    yield "input_row_relay", True, ("E130",), rows + relay + indirect
    owned = rows.replace("void):", "void uses alloc) uses alloc:")
    yield "input_row_owner", False, ("E132",), "import std/str\n" + owned + """test "owner":
 b=str.buf_from("row")
 read(b.as_str(),|row| { b.push("grow the buffer to replace the owner"); assert(row.src.len==3) })
"""


def literal_readers():
    base = """mut counter uint
check(cb Fn(str,str) bool uses alloc mem,err *str) bool uses alloc mem: cb("error",*err)
read() bool uses alloc mem:
 s="ok"
 check(|k,v| k=="error"&&v=="ok",err=&s)
"""
    yield "literal_text", True, (), base
    yield "literal_named", True, (), """mut counter uint
check(err *str,cb Fn(str,str) bool uses alloc mem) bool uses alloc mem: return cb("error",*err)
read() bool uses alloc mem:
 s="ok"
 check(cb=|k,v| k.len==v.len,err=&s)
"""
    call = base.split("read()")[0]
    forwarded = """forward(cb Fn(str,str) bool uses alloc mem) bool uses alloc mem:
 s="ok"
 check(cb,&s)
"""
    yield "literal_forwarded", False, ("E122",), call + forwarded
    # Specializing the literal at the first call must preserve the wrapper's stored effect.
    yield "literal_save", False, ("E122",), base + """save(out *str) bool uses alloc mem:
 s="ok"
 check(|k,v| { *out=v; true },&s)
"""
    yield "literal_address", True, ("E122",), base.replace('k=="error"&&v=="ok"', '(v.ptr as uint)==0')
    yield "literal_wrapper_store", False, ("E122",), """mut counter uint
remember(cb Fn(str,str) bool uses alloc mem,err *str,out *str) bool uses alloc mem:
 *out=*err
 cb("error",*err)
read(out *str) bool uses alloc mem:
 s="ok"
 remember(|k,v| k.len==v.len,err=&s,out=out)
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    binaries = (args.stage0.resolve(), args.selfhost.resolve())
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_open_world_", dir=ROOT / "target") as tmp:
        path = Path(tmp) / "main.qq"
        interfaces = ((name, not expected and name != "boxed_receiver", expected, source)
                      for name, expected, source in cases())
        for name, ordinary_ok, expected, source in (*interfaces, *scalar_globals(), *readonly_text_record()):
            path.write_text(source)
            pair = [run(binary, "main.qq", ordinary_ok, cwd=tmp)[0] for binary in binaries]
            compare(*pair)
            actual = Counter(row["code"] for row in pair[0]["findings"])
            assert actual == Counter(expected), (name, actual, expected)


if __name__ == "__main__":
    main()
