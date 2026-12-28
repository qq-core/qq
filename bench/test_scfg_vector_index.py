#!/usr/bin/env python3
"""Check same-call descriptor table reads in both Safety CFG solvers."""
import argparse
from collections import Counter
import os
from pathlib import Path
import tempfile

from safety_cfg_parity import ROOT, compare, run
from test_scfg_cutover_gate import check


def payload_cases():
    prefix = """import std/vec
import std/str
struct Box: item str
struct View: box Box, n uint
struct Pair: left,right str
"""
    caller = """read() uses alloc mem:
 b=str.buf_from("owner")
 v=vec.new<str>()
 v.push(b.as_str())
"""
    for name, ty, value, read, kind in (
        ("nested", "View", "View{Box{x},1}", "s.box.item.len", "write"),
        ("scalar", "View", "View{Box{x},1}", "s.n", "pass"),
        ("tuple", "(str,uint)", "(x,1)", "s.0.len", "write"),
        ("optional", "?str", "x", 's ?? ""', "write"),
        ("array", "str[1]", "[x]", "s[0].len", "write"),
        ("sibling", "Pair", 'Pair{x,"z"}', "s.right.len", "legacy_write"),
        ("other_index", "str[2]", '[x,"z"]', "s[1].len", "legacy_write"),
    ):
        get = f"get(v *Vec<str>) {ty} uses mem:\n x=v[0]\n {value}\n"
        body = f" s=get(&v)\n b.clear()\n _={read}\n"
        yield "wrapped_vector_" + name, prefix + get + caller + body, kind
    pair = prefix + "struct Wrapped: row Pair\n"
    caller_pair = caller.replace("new<str>", "new<Pair>").replace("b.as_str()", 'Pair{b.as_str(),"z"}')
    for name, definition, call in (
        ("return", "get(v *Vec<Pair>) Wrapped uses mem:\n Wrapped{v[0]}", "s=get(&v)"),
        ("store", "get(v *Vec<Pair>,s *Wrapped) uses mem:\n s.row=v[0]", "s=Wrapped{}\n get(&v,&s)"),
    ):
        body = f" {call}\n b.clear()\n _=s.row.right.len\n"
        yield "nested_sibling_" + name, pair + definition + "\n" + caller_pair + body, "legacy_write"
    for name, store, field, kind in (
        ("indexed", "out.left=v[0]", "left", "write"),
        ("named", "x=v[0]\n out.left=x[..1]", "left", "write"),
        ("sibling", "out.left=v[0]", "right", "legacy_write"),
    ):
        save = f"save(v *Vec<str>,out *Pair) uses mem:\n {store}\n"
        body = f" p=Pair{{}}\n save(&v,&p)\n b.clear()\n _=p.{field}.len\n"
        yield "stored_vector_" + name, prefix + save + caller + body, kind


def record_vector_copy():
    table = """import std/vec
struct Snap: word str
grow(v *Vec<str>) uses alloc: v.reserve(4096)
"""
    read = "read(v *Vec<str>,i uint) uses alloc mem:\n"
    use = " grow(v)\n _=saved.word.len\n"
    for name, binding in (("named", "saved=Snap{word=v[i&1]}"), ("typed", "saved Snap=Snap{v[0]}")):
        yield "record_copy_" + name, table + read + f" {binding}\n" + use, "pass"
    put = table + "put(v *Vec<str>,s Snap) uses alloc: v.push(s.word)\n" + read
    yield "record_copy_finished", put + " saved=Snap{v[0]}\n put(v,saved)\n", "pass"
    yield "record_copy_operand", put + " put(v,Snap{v[0]})\n", "cutover_alias"
    yield "record_copy_nested", table + """amount(v *Vec<str>) uint uses alloc { grow(v);1 }
use_word(s Snap,n uint): _=s.word.len
""" + read + " use_word(Snap{v[0]},amount(v))\n", "alias"
    yield "record_copy_slot", table.replace("word str", "word *str") + read + (
        " saved=Snap{word=&v[0]}\n grow(v)\n _=saved.word\n"
    ), "write"
    yield "record_copy_backing", "import std/str\n" + table + """read(v *Vec<str>,b *str.Buf) uses alloc mem:
 v.push(b.as_str())
 saved=Snap{v[0]}
 grow(v)
 b.clear()
 _=saved.word.len
""", "write"
    yield "record_copy_return", "import std/str\n" + table + """get(v *Vec<str>) Snap uses mem:
 saved=Snap{v[0]}
 saved
read() uses alloc mem:
 b=str.buf_from("owner")
 v=vec.new<str>()
 v.push(b.as_str())
 saved=get(&v)
 b.clear()
 _=saved.word.len
""", "write"


def cases():
    yield from record_vector_copy()
    yield from payload_cases()
    guarded = """import std/vec
f(b bool) uses alloc:
 v=vec.new<uint>()
 base uint[1]
 view const []uint=base[..]
 for i..2:
  if b&&v.len==0: v=vec.from([1])
  if v.len!=0: view=v[..]
 _=view.len
"""
    yield "length_guard", guarded, "guarded"
    yield "replace_nonempty", guarded.replace("b&&v.len==0", "b"), "write"
    yield "slice_empty", guarded.replace("v.len!=0", "b||v.len!=0"), "write"
    yield "fixed_other_length", guarded.replace("b&&v.len==0", "b&&base.len==0"), "guarded"
    yield "nonempty_other_length", guarded.replace("b&&v.len==0", "b&&base.len==1"), "write"
    unrelated = guarded.replace("f(b bool)", "f(b bool,other []uint)")
    yield "other_length", unrelated.replace("b&&v.len==0", "b&&other.len==0"), "write"
    yield "clear_guarded", guarded.replace(" _=view", " v.clear()\n _=view"), "write"
    alias = guarded.replace("  if b", "  alias=&v\n  alias.clear()\n  if b")
    yield "alias_guarded", alias, "write"
    mixed = guarded.replace("base uint[1]", "base=vec.from([1])")
    yield "borrowed_elsewhere", mixed.replace(" _=view", " base.clear()\n _=view"), "write"
    inside = guarded.replace(" v=vec.new<uint>()\n", "").replace("  if b", "  v=vec.new<uint>()\n  if b")
    yield "loop_owner", inside, "write"
    loop = """import std/vec
f(src []uint,b bool) uses alloc:
 v=vec.from<uint>(src)
 x=src
 while v.len!=0:
  x=v[..]
 v=vec.from<uint>(src)
 _=x.len
"""
    yield "loop_empty_exit", loop, "guarded"
    yield "loop_break_exit", loop.replace("  x=v[..]", "  x=v[..]\n  if b: break"), "write"
    prefix = """import std/vec
f(s str) uses alloc:
 v=vec.new<str>()
 v.push("x")
"""
    descriptor = prefix.replace('"x"', 's')
    yield "external_slices", prefix + " v.push(s[..1])\n v.push(s[1..])\n", "pass"
    yield "external_loop", prefix + " for i..s.len: v.push(s[i..])\n v.push(s[..])\n", "pass"
    yield "same_table_after_external", prefix + " v.push(s[..1])\n v.push(v.as_slice()[0])\n", "alias"
    yield "literal", prefix + " v.push(v.as_slice()[0])\n", "alias"
    yield "descriptor", descriptor + " v.set(0,v.as_const_slice()[0])\n", "alias"
    yield "pointer", prefix + " p=&v\n v.push(p.as_slice()[0])\n", "alias"
    yield "subslice", prefix + " v.push(v.as_slice()[0][..1])\n", "alias"
    yield "const_subslice", descriptor + " v.push(v.as_const_slice()[0][..1])\n", "alias"
    yield "set_subslice", descriptor + " v.set(0,v.as_slice()[0][..1])\n", "alias"
    yield "array", prefix + " v.push([v.as_slice()[0]][0])\n", "alias"
    yield "branch", prefix + ' v.push(if s.len>0: v.as_slice()[0] else: "a")\n', "alias"
    record = """import std/vec
struct Out: name str, texts vec.Vec<str>, ids vec.Vec<uint>
"""
    for name, store, call in (("field", "out.name=part", "put(part,out)"),
                              ("vector", "out.texts.push(part)", "out.add(part)")):
        helper = ("put(s str,out *Out) uses alloc: out.ids.push(s.len)" if name == "field"
                  else "Out.add(s str) uses alloc: ids.push(s.len)")
        yield "retained_record_" + name, record + f"""{helper}
parse(raw str,out *Out,i uint) uses alloc:
 for j..2:
  part=raw[i..]
  if j==0: {store}
  else: {call}
""", "pass"
    for args, call in (("s str,out *Out", "s,out"), ("out *Out,s str", "out,s")):
        yield "stored_write_" + call[0], record + f"""put({args}) uses alloc: out.ids.push(s.len)
parse(s str,out *Out) uses alloc:
 out.name=s
 xs=out.ids.as_slice()
 put({call})
 _=xs.len
""", "write"
    siblings = record.replace("ids vec.", "ids,other vec.")
    for name, body, kind in (
        ("other", "out.other.push(s.len)", "sibling"),
        ("same", "out.ids.push(s.len)", "write"),
        ("deferred", "defer { out.ids.push(1) }\n out.other.push(s.len)", "write"),
    ):
        yield "named_record_" + name, siblings + f"""put(s str,out *Out) uses alloc:
 {body}
parse(s str,out *Out) uses alloc:
 out.name=s
 xs=out.ids.as_slice()
 put(out=out,s=s)
 _=xs.len
""", kind
    yield "retained_table_argument", record + """put(s str,out *Out) uses alloc: out.texts.push(s)
parse(s str,out *Out) uses alloc:
 out.texts.push(s)
 put(out.texts.as_slice()[0],out)
""", "alias"
    yield "retained_fields", """import std/vec
struct Out: ids vec.Vec<uint>, name str, texts vec.Vec<str>
parse(raw str,out *Out) uses alloc:
 for i..2:
  part=raw[..]
  out.ids.push(i)
  if i==0: out.name=part
  else: out.texts.push(part)
""", "pass"
    yield "retained_field_table", """import std/vec
struct Out: ids vec.Vec<uint>, name str, texts vec.Vec<str>
use_part(raw str,out *Out) uses alloc:
 out.name=raw[..]
 out.texts.push(raw[..])
 out.texts.push(out.texts.as_slice()[0])
""", "alias"
    yield "other_arm", prefix + """ w=vec.new<str>()
 w.push("y")
 v.push(if s.len>0: w.as_slice()[0] else: v.as_const_slice()[0])
""", "alias"
    yield "match", prefix + " v.push(match s.len>0 {true: v.as_slice()[0]; false: s})\n", "alias"
    yield "match_copy", prefix + ' v.push(match s.len>0 {true: { x=v.as_slice()[0]; x }; false: s})\n', "pass"
    # Both arms join with the same two pointer targets. Only one arm reads a table.
    for selected, other, kind in (("v", "w", "alias"), ("w", "v", "legacy_alias")):
        yield "branch_pointer_" + selected, prefix + f""" w=vec.new<str>()
 w.push("y")
 p=&v
 v.push(if s.len>0 {{ p=&{selected}; p.as_const_slice()[0] }} else {{ p=&{other}; s }})
""", kind
    yield "nested_branch", prefix + ' v.push(if s.len>0: (if s.len>1: v.as_slice()[0] else: "q") else: s)\n', "alias"
    yield "trust_tail", prefix + ' v.push(trust { if s.len>0: v.as_slice()[0] else: s })\n', "alias"
    fallible = prefix.replace("f(s str)", "recover(s str) str!empty { s.len>0 else empty; s }\nf(s str)")
    yield "catch_tail", fallible + " v.push(recover(s) !empty: v.as_const_slice()[0])\n", "alias"
    yield "catch_copy", fallible + " v.push(recover(s) !empty: { x=v.as_const_slice()[0]; x })\n", "pass"
    yield "argument", """import std/vec
append(s str,v *vec.Vec<str>) uses alloc: v.push(s)
f() uses alloc:
 v=vec.new<str>()
 v.push("x")
 append(v.as_const_slice()[0],&v)
""", "alias"
    row = """import std/vec
struct Row: text str, n uint
f(s str) uses alloc:
 v=vec.new<Row>()
 v.push(Row{"x",1})
"""
    yield "record", row + " v.push(v.as_slice()[0])\n", "alias"
    yield "field", row + " v.push(Row{v.as_slice()[0].text,0})\n", "alias"
    yield "field_subslice", row.replace('"x"', 's') + " v.push(Row{v.as_slice()[0].text[..1],0})\n", "alias"
    yield "scalar_field", row + " v.push(Row{s,v.as_slice()[0].n})\n", "pass"
    yield "condition", prefix + ' v.push(if v.as_slice()[0].len>0: s else: "a")\n', "pass"
    yield "bound", prefix + " v.push(s[..v.as_slice()[0].len])\n", "pass"
    yield "branch_copy", prefix + ' v.push(if s.len>0 { x=v.as_slice()[0]; x } else { "a" })\n', "pass"
    # The legacy checker still reports E132 for the named copy. Its table read has finished.
    yield "copied", prefix + " x=v.as_slice()[0]\n v.push(x[..1])\n", "legacy_alias"
    indexed = """import std/vec
append(v *Vec<str>,s str) uses alloc:
 if s.len>0: v.push("x")
read(v *Vec<str>) uses alloc mem:
"""
    yield "indexed_input_copy", indexed + " s=v[0]\n append(v,s)\n", "pass"
    yield "indexed_input_call", indexed + " append(v,v[0])\n", "cutover_alias"
    yield "indexed_input_address", indexed + ' p=&v[0]\n v.push("x")\n _=p\n', "write"
    retained = indexed.replace("read(v *Vec<str>)", "read(v *Vec<str>,buf bytes)")
    for operation, store in (("push", "v.push(buf as str)"), ("assign", "v[0]=buf as str")):
        yield "indexed_input_" + operation, retained + f" {store}\n s=v[0]\n buf[0]=1\n _=s.len\n", "write"
    yield "indexed_input_row", """import std/vec
struct Row: name str, n uint
append(v *Vec<Row>) uses alloc: v.push(Row{"new",1})
read(v *Vec<Row>) uint uses alloc mem:
 x=v[0]
 append(v)
 x.name.len
""", "pass"
    incoming = """import std/vec
emit(s str,out *vec.Vec<str>) uses alloc:
"""
    rows = """import std/vec
struct Row: key str, value str
emit(key,value str,out *vec.Vec<Row>) uses alloc:
"""
    push = "out.push(Row{key[..] value})"
    yield "incoming_rows", rows + f" for i..2: {push}\n", "pass"
    yield "incoming_table_read", rows + f" {push}\n out.push(Row{{out.as_slice()[0].key value}})\n", "alias"
    yield "incoming_table_write", rows + f" {push}\n saved=out.as_slice()\n {push}\n _=saved.len\n", "write"
    for name, take, read in (
        ("slice", "out[..]", "saved.len"),
        ("ref", "out.ref(0)", "saved.key.len"),
        ("optional_ref", "out.at(0) ?? return", "saved.key.len"),
    ):
        body = rows + f" {push}\n saved={take}\n"
        yield "incoming_table_" + name, body + f" {push}\n _={read}\n", "write"
        yield "incoming_finished_" + name, body + f" _={read}\n {push}\n", "pass"
    # Legacy retains the table when the copied value contains strings.
    yield "incoming_copied_element", rows + f" {push}\n saved=out.get(0)\n {push}\n _=saved.key.len\n", "legacy_write"
    copied = rows + f" {push}\n p=out\n"
    yield "incoming_copy_read", copied + " out.push(Row{p.as_slice()[0].key value})\n", "alias"
    yield "incoming_copy_write", copied + f" saved=p.as_slice()\n {push}\n _=saved.len\n", "write"
    slots = rows.replace("out *", "out,other *") + f" {push}\n"
    yield "incoming_rebind", slots + " p=out\n out=other\n _=p.len\n", "pass"
    yield "incoming_forwarded", """import std/vec
collect(entry str,roots *vec.Vec<str>) uses alloc: roots.push(entry)
append(roots *vec.Vec<str>,entry str) uses alloc:
 roots.push(entry)
 collect(entry,roots)
""", "pass"
    yield "incoming_overlap", """import std/vec
pair(a,b *vec.Vec<str>) uses alloc:
 a.push("x")
 b.push("y")
emit(roots *vec.Vec<str>,entry str) uses alloc:
 roots.push(entry)
 p=roots
 pair(p,roots)
""", "alias"
    yield "incoming_swap", slots + " out,other=(other,out)\n _=other.len\n", "pass"
    kept = "import std/str\n" + rows + f" {push}\n"
    yield "incoming_element_lifetime", kept + """read() uses alloc:
 b=str.buf_from("key")
 out=vec.new<Row>()
 emit(b.as_str(),"v",&out)
 b.close()
 _=out.get(0).key
""", "write"
    # A getter can return bytes retained by an element through any selected table address.
    for name, elem, ret, stored, result, field in (
        ("string", "str", "str", "b.as_str()", "x", ""),
        ("row", "Row", "Row", "Row{b.as_str()}", "x", ".name"),
        ("field", "Row", "str", "Row{b.as_str()}", "x.name", ""),
    ):
        table = f"""import std/vec
import std/str
struct Row: name str
get(v *Vec<{elem}>) {ret} uses mem:
 x=v[0]
 {result}
read(flag bool) uses alloc mem:
 b=str.buf_from("key")
 v=vec.new<{elem}>()
 v.push({stored})
"""
        yield "returned_vector_" + name, table + f" s=get(&v)\n b.clear()\n _=s{field}.len\n", "write"
        if name == "string":
            join = " w=vec.new<str>()\n p=if flag: &v else: &w\n s=get(p)\n"
            yield "returned_vector_join", table + join + " b.close()\n _=s.len\n", "write"
            other = ' a=str.buf_from("a")\n s=get(&v)\n a.clear()\n _=s.len\n'
            yield "returned_vector_other", table + other, "pass"
    pair = incoming.replace("emit(s str", "emit(key,value str") + " out.push(key)\n out.push(value)\n"
    for elem, helper, first, second in (
        ("str", pair, "out.get(0)", "out.get(1)"),
        ("Row", rows + " out.push(Row{key value})\n", "out.get(0).key", "out.get(0).value"),
    ):
        inputs = "import std/str\n" + helper + f"""read() uses alloc:
 a=str.buf_from("a")
 b=str.buf_from("b")
 out=vec.new<{elem}>()
 emit(a.as_str(),b.as_str(),&out)
"""
        yield "independent_inputs_" + elem, inputs + " b.clear()\n _=a.len\n", "pass"
        yield "retained_first_" + elem, inputs + f" a.clear()\n _={first}.len\n", "write"
        yield "retained_second_" + elem, inputs + f" b.clear()\n _={second}.len\n", "write"
    yield "pointer_input", incoming + " out.push(s)\n" * 3, "pass"
    yield "pointer_copy", incoming + " p=out\n for i..2: p.push(s)\n", "pass"
    yield "pointer_watch", """import std/vec
append(s str,a,b *vec.Vec<str>,flag bool) uint uses alloc:
 watch=&s
 p=if flag: a else: b
 for i..2: p.push(s)
 (*watch).len
""", "pass"
    yield "retained", prefix + """ x=v.as_slice()
 v.push(v.as_slice()[0])
 _=x.len
""", "stale"
    yield "retained_table", incoming + """ out.push(s)
 x=out.as_slice()
 out.push(out.as_slice()[0])
 _=x.len
""", "stale"
    rebound = prefix + """ w=vec.new<str>()
 w.push("y")
 p=&v
 p=&w
"""
    yield "rebound", rebound + " v.push(p.as_const_slice()[0])\n", "pass"
    yield "rebound_subslice", rebound + " v.push(p.as_const_slice()[0][..1])\n", "pass"
    yield "separate", prefix + " w=vec.new<str>()\n w.push(v.as_slice()[0])\n", "pass"
    yield "read_only", """import std/vec
read(a,b str): _=a.len+b.len
f() uses alloc:
 v=vec.new<str>()
 v.push("x")
 read(v.as_slice()[0],v.as_slice()[0])
 v.push("y")
""", "pass"
    # The call stores into a possible table after the two pointer alternatives join.
    joined = """import std/vec
struct Pair: first str, second str
put(s,t str,v *vec.Vec<Pair>) uses alloc: v.push(Pair{s t})
read(which bool) uses alloc:
 a byte[4]
 b byte[4]
 x=vec.new<Pair>()
 y=vec.new<Pair>()
 p=if which: &x else: &y
 put(a as str,b as str,p)
"""
    yield "joined_live", joined + " _=p.get(0).first.len\n", "pass"
    yield "joined_first", joined + " a[0]=3\n _=p.get(0).first.len\n", "write"
    yield "joined_copy", joined + " item=p.get(0)\n b[0]=3\n _=item.second.len\n", "write"
    yield "joined_slice", joined + " saved=p.as_const_slice()\n a[0]=3\n _=saved[0].first.len\n", "write"
    yield "joined_rebound", joined + """ z=vec.from([Pair{"x" "y"}])
 p=&z
 a[0]=3
 _=p.get(0).first.len
""", "pass"
    filled = """import std/str
import std/vec
struct Data: first,second vec.Vec<str>
read(d *Data,b *str.Buf,flag bool) uses alloc:
 d.first.push(b.as_str())
"""
    reset = " d.first.clear()\n b.clear()\n"
    read = " _=d.first.get(0).len\n"
    yield "cleared_field", filled + reset + ' d.first.push("new")\n' + read, "pass"
    # These stored views outlive their buffer even though the ordinary checker accepts them.
    yield "cleared_sibling", filled + reset.replace("first", "second") + read, "stored"
    yield "cleared_branch", filled + " if flag:" + reset + read, "stored"
    saved = filled + " old=d.first.get(0)\n"
    yield "cleared_saved_view", saved + reset + " _=old.len\n", "write"
    # Do not instantiate Vec<Entry>.close elsewhere in these cases.
    slot = """import std/vec
struct Entry: n uint
read(v *vec.Vec<Entry>):
"""
    for name, access, mutation in (
        ("pop", "v.ref(0)", "_=v.pop()"),
        ("clear", "v.ref_mut(0)", "v.clear()"),
        ("truncate", "&v[0]", "v.truncate(0)"),
    ):
        yield "removed_slot_" + name, slot + f" p={access}\n {mutation}\n _=p.n\n", "write"
    yield "copied_slot", slot + " n=v.ref(0).n\n _=v.pop()\n _=n\n", "pass"
    yield "recycled_scalar_payload", """import std/vec
struct Val: n uint
struct Env: vals Vec<Val>
struct State: pool Vec<Env>, count uint
touch(v *State,e *Env):
 v.count++
 e.vals[0].n++
take(v *State) Env uses alloc: v.pool.pop() ?? Env{}
recycle(v *State) uses alloc:
 c=take(v)
 v.pool.push(c)
run(v *State,e *Env) uses alloc:
 recycle(v)
 touch(v,e)
""", "pass"
    for method, acquire in (
        ("pop", "use item=items.pop() ?? Item{}"),
        ("take", "use moved=items.take()\n item=moved.ref(0)"),
        ("into_iter", "use moved=items.into_iter()\n use item=moved.next() ?? Item{}"),
    ):
        yield method + "_preserves_payload_view", f"""import std/str
import std/vec
struct Item: text str, words Vec<uint>
read() uses alloc:
 use owner=str.buf_from("retained text")
 use items=vec.new<Item>()
 items.push(Item{{text=owner.as_str() words=vec.new<uint>()}})
 {acquire}
 owner.clear()
 _=item.text.len
""", "write"
    yield "pop_invalidates_slot_loan", """import std/vec
struct Item: words Vec<uint>
read(v *Vec<Item>) uses alloc:
 p=v.ref(0)
 use item=v.pop() ?? Item{}
 _=p.words.len
""", "write"
    # The previous owner and the moved value have independent storage after a transfer.
    for name, source, result, move, mutation in (
        ("take", "Vec<uint>", "moved.as_slice()", "v.take()", "moved.push(2)"),
        ("next", "vec.VecIntoIter<str.Buf>", "moved.as_str()", "v.next() ?? str.buf_new()", "moved.clear()"),
    ):
        old = "v.push(2)" if name == "take" else "_=v.next()"
        for target, action, kind in (("source", old, "pass"), ("result", mutation, "write")):
            yield f"{name}_{target}", f"""import std/vec
import std/str
f(v *{source}) uses alloc:
 use moved={move}
 saved={result}
 {action}
 _=saved.len
""", kind
    yield "into_iter_detached", """import std/vec
f(v *Vec<Vec<uint>>) uses alloc:
 use it=v.into_iter()
 v.push(vec.new<uint>())
 use item=it.next() ?? vec.new<uint>()
 _=item.len
""", "pass"
    for method in ("take", "into_iter"):
        yield method + "_slot", f"""import std/vec
f(v *Vec<uint>) uses alloc:
 saved=v.as_slice()
 use moved=v.{method}()
 _=saved.len
""", "write"
    yield "generic_close", """struct Entry: n uint
struct Bag: ptr *Entry, len uint
Bag.item() const *Entry: ptr
Bag.shrink(): len--
Bag.close<T>(): _=len
read(v *Bag):
 p=v.item()
 v.shrink()
 _=p.n
""", "write"
    yield "scalar", """import std/vec
f() uses alloc:
 v=vec.new<uint>()
 v.push(1)
 v.push(v.as_slice()[0])
""", "pass"
    # A borrowed label cannot supply the loan for the owned vector in the same record.
    bag = """import std/vec
struct Bag: data,other Vec<uint>, label []uint
Bag.saved() []uint: data.as_slice()
Bag.edit() uses alloc: data.push(9)
f() uses alloc:
 use src=vec.new<uint>()
 use p=Bag{vec.new<uint>(),vec.new<uint>(),src.as_slice()}
 p.data.push(1)
"""
    for name, expr, read in (
        ("slice", "p.data.as_slice()", "v.len"),
        ("pointer", "p.data.ref(0)", "v"),
        ("method", "p.saved()", "v.len"),
    ):
        loan = bag + f" v={expr}\n"
        yield "record_owner_" + name, loan + f" p.edit()\n _={read}\n", "write"
        yield "record_owner_sibling_" + name, loan + f" p.other.push(2)\n _={read}\n", "legacy_write"
    yield "record_owner_stored", bag + " p.label=p.data.as_slice()\n v=p.label\n p.edit()\n _=v.len\n", "write"
    yield "record_owner_rebind", """import std/str
struct Pair: a str.Buf
f() uses alloc:
 use p=Pair{str.buf_new()}
 use r=Pair{str.buf_new()}
 q=&p
 saved=q.a.as_str()
 q=&r
 _=saved.len
""", "pass"
    fields = """import std/vec
struct Data: a,b vec.Vec<uint>
use_both(x,y []uint) uint: x.len+y.len
"""
    yield "copied_fields", fields + "f(p *Data) uint:\n d=p\n use_both(d.a.as_slice(),d.b.as_slice())\n", "pass"
    yield "copied_same", fields + "f(p *Data) uint:\n d=p\n use_both(d.a.as_slice(),d.a.as_slice())\n", "alias"
    yield "optional_fields", fields + "f(p ?*Data) uint: if d=p: use_both(d.a.as_slice(),d.b.as_slice()) else: 0\n", "pass"
    yield "parameter_index_copy", """import std/vec
f(p *vec.Vec<str>) uses alloc:
 p.push(p.as_slice()[0])
""", "alias"

    edit = """import std/vec
struct State: values Vec<uint>
struct Generator: sm *State, slots,reach Vec<uint>
mark(g *Generator, i uint) uses alloc:
 if i<g.sm.values.len && g.slots[i]==0:
  g.slots[i]=g.reach.len+1
  g.reach.push(i)
"""
    body = """run(sm *State) uses alloc:
 g=Generator{=sm slots=vec.filled<uint>(sm.values.len,0) reach=vec.new<uint>()}
"""
    read = "read(s *State) uint: s.values.len\n"
    call = " mark(&g,0)\n"
    yield "param0_vec_sibling", edit + read + body + call + " _=read(g.sm)\n", "pass"
    yield "param0_vec_same", edit + body + " v=g.slots[..]\n" + call + " _=v[0]\n", "write"
    yield "param0_vec_pointer", """import std/vec
struct Generator: slots Vec<uint>, forwarded *Vec<uint>
mark(g *Generator, i uint) uses alloc:
 if i<g.forwarded.len && g.slots[i]==0:
  g.slots[i]=1
  g.forwarded[i]=i+1
run(values *Vec<uint>) uses alloc:
 g=Generator{vec.filled<uint>(values.len,0),values}
 v=values[..]
 mark(&g,0)
 _=v[0]
""", "cutover_write"
    yield "param0_vec_escape", (
        edit + body.replace(") uses", ") []uint uses") + call + " g.slots[..]\n"
    ), "escape"


    rebound = """import std/vec
struct Data: slots Vec<uint>, next ?*Data
edit(g *Data) uses alloc: g.slots[0]=1
change(g *Data,b bool) uses alloc:
 if b:
  if next=g.next: g=next
"""
    caller = """run(b bool) uses alloc:
 target=Data{slots=vec.filled<uint>(1,1)}
 first=Data{slots=vec.filled<uint>(1,1) next=&target}
 saved=target.slots[..]
 change(&first,b)
 _=saved[0]
"""
    yield "param0_vec_rebound_index", rebound + " g.slots[0]=1\n" + caller, "rebound_index"
    yield "param0_vec_rebound_forward", rebound + " edit(g)\n" + caller, "rebound_forward"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, required=True)
    parser.add_argument("--selfhost", type=Path, required=True)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if os.path.samefile(*binaries):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    total = failures = 0
    with tempfile.TemporaryDirectory(prefix="scfg_index_", dir=ROOT / "target") as folder:
        for name, source, kind in cases():
            total += 1
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            last = len(source.splitlines())
            expected = Counter()
            if kind in ("alias", "cutover_alias", "stale"):
                expected["E132", last - int(kind == "stale"), 2] += 1
            if kind in ("stale", "write", "stored", "cutover_write"):
                expected["E130", last, 4] += 1
            if kind == "escape":
                expected["E122", last - 3, 1] += 1
            if kind in ("rebound_index", "rebound_forward"):
                expected["E130", last - 6, 2 if kind == "rebound_index" else 7] += 1
                expected["E130", last, 4] += 1
            try:
                legacy_ok = kind in ("pass", "stored", "cutover_alias", "cutover_write")
                reports = [run(b, path.relative_to(ROOT), legacy_ok)[0] for b in binaries]
                compare(*reports)
                assert reports[0]["fns_solved"] and not reports[0]["fns_widened"], reports[0]
                shadow = Counter((r["code"], r["primary"]["line"], r["primary"]["col"])
                                 for r in reports[0]["findings"])
                first, second = (check(b, path) for b in binaries)
                assert first == second, "cutover diagnostics differ"
                assert shadow == first[0] == expected, (shadow, first[0], expected)
            except (AssertionError, ValueError) as error:
                print("FAIL", name, error)
                failures += 1
    print(f"Vector table reads {total - failures}/{total} paired cases passed")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
