"""Views through owned fields and stored pointers."""

from . import Case

_TABLE = """import std/vec
import std/str
struct Row: text str
struct Table: rows vec.Vec<Row>, data str.Buf
Table.close() uses alloc { rows.close(); data.close() }
Table.grow() uses alloc: data.reserve(4096)
struct Holder: p *Table
"""


_OPTIONAL_CAPTURE = """struct Cell: value uint
call(cb Fn()): cb()
check_copy():
 a=Cell{1}
 b=Cell{2}
 p ?*Cell=&a
 call(|| {
"""


def _nested_receiver(depth, action):
    for level in range(depth, 2, -1):
        action = f"nested{level} Fn() void uses alloc=|| {{ {action} }}; nested{level}()"
    return f"""
import std/vec
struct Grid: rows vec.Vec<uint>
Grid.extend() uses alloc: self.rows.push(13)
Grid.walk() uses alloc:
 outer Fn() void uses alloc=|| {{
  view=self.rows.as_slice()
  inner Fn() void uses alloc=|| {{ {action} }}
  inner()
  _=view.len
 }}
 outer()
main() uses alloc:
 use grid=Grid{{rows=vec.new<uint>()}}
 grid.walk()
"""


CASES = [
    *(Case(f"nested_receiver_{name}{suffix}", "temporal", "check", expected, _nested_receiver(depth, action))
      for depth, suffix in ((2, ""), (3, "_depth3"), (4, "_depth4"))
      for name, action, expected in (
        ("read", "_=self.rows.len", "pass"),
        ("write", "self.extend()", "err:E130"),
    )),
    Case("captured_optional_input", "temporal", "check", "pass",
         "struct Datum: item int\napplyOne(op Fn()): op()\ncheckOne(first *Datum):\n slot ?*Datum=none\n applyOne(||{\n  slot??=first\n  saved=slot\n  first.item=3\n  if row=saved: row.item=4\n })\n"),
    Case("captured_optional_save", "temporal", "check", "pass",
         _OPTIONAL_CAPTURE + "  save=p; p=&b; if old=save: old.value=3\n })\n"),
    Case("captured_optional_slot", "temporal", "check", "err:E130",
         _OPTIONAL_CAPTURE + "  addr=&p; p=&b; if old=*addr: old.value=3\n })\n"),
    Case("captured_optional_owner_after", "temporal", "check", "err:E130",
         _OPTIONAL_CAPTURE + "  save=p; p=&b; a.value=3; if old=save: old.value=4\n })\n"),
    Case("captured_optional_second_rebind", "temporal", "check", "pass",
         _OPTIONAL_CAPTURE + "  p=&b; p=&a; save=p; b.value=3; if old=save: old.value=4\n })\n"),
    Case("captured_optional_replacement", "temporal", "check", "err:E130",
         _OPTIONAL_CAPTURE + "  p=&b; save=p; b.value=3; if old=save: old.value=4\n })\n"),
    Case("captured_optional_slot_record", "temporal", "check", "err:E130",
         """struct Link: slot *?*Link
call(cb Fn()): cb()
check_copy():
 prior ?*Link=none
 original=Link{&prior}
 p ?*Link=&original
 call(|| {
  item=Link{&p}
  saved ?*Link=&item
  p=none
  if old=saved: _=*old.slot
 })
"""),
    *(
        Case("nested_view_2_" + target, "temporal", "check", result, f"""import std/str
main() uses alloc:
 use source=str.buf_new()
 use other=str.buf_new()
 text str=source
 run0=||:
  run1=||:
   read=||:
    _=text.len
   {target}.push("x")
   read()
  run1()
 run0()
""", selfhost_strict=True)
        for target, result in (("source", "err:E130"), ("other", "pass"))
    ),
    Case("capture_pointer_writer", "temporal", "check", "err:E130", """struct Cell: n uint
struct Record: item *Cell
invoke(f Fn()): f()
fill():
 cell=Cell{3}
 rec=Record{item=&cell}
 ptr=rec.item
 invoke(|| {
  copy=ptr
  other=rec.item
  other.n=5
  copy.n=7
 })
""", must_contain=("use of 'copy' invalidated by mutation of 'ptr'",), selfhost_strict=True),
    *(
        Case("capture_binding_" + kind + "_" + target, "temporal", "check", result,
             setup + f""" run=||:
  _ = source.cap
  _ = other.cap
  copy=text
  {target}.{change}
  _=copy.len
 run()
""", selfhost_strict=True)
        for kind, setup, change in (
            ("buffer", """import std/str
main() uses alloc:
 use source=str.buf_new()
 use other=str.buf_new()
 text str=source
""", 'push("x")'),
            ("arena", """import std/mem
main() uses alloc:
 use source=mem.arena_new(64)
 use other=mem.arena_new(64)
 text=source.dup("view") ?? ""
""", "reset()"),
        )
        for target, result in (("source", "err:E130"), ("other", "pass"))
    ),
    *[
        Case("owner_pointer_retained_" + name + suffix, "temporal", "check", expected,
             """import std/vec
keep(p const *Vec<str>,out *Vec<str>) uses alloc: out.push(p.get(0))
add(a const []str,out *Vec<str>) uses alloc: out.push(a[0])
touch(out *Vec<str>) uses alloc: out.push("word")
run(p const *Vec<str>,out *Vec<str>) uses alloc:
 a=p.as_const_slice()
 out.push(p.get(0))
 """ + store + "\n " + use + "\n", selfhost_strict=True)
        for name, use, code in (
            ("same_call", "add(p.as_const_slice(),out)", "err:E132"),
            ("later_read", "touch(out)\n _=a[0]", "err:E130"),
        )
        for suffix, store, expected in (
            ("_after_view", "keep(p,out)", code),
            ("_views_only", "out.push(p.get(1))", "pass"),
        )
    ],
    *[
        Case("owner_pointer_retained_field_" + name, "temporal", "check", expected,
             """import std/str
struct Pair: a,b str.Buf
save(p const *Pair,s *str): *s=p.b.as_str()
run(p *Pair) uses alloc:
 s=p.a.as_str()
""" + action + """ p.b.push("word")
 _=s.len
""", selfhost_strict=True)
        for name, action, expected in (
            ("updated", " save(p,&s)\n", "err:E130"),
            ("unchanged", "", "pass"),
        )
    ],
    *[
        Case("owner_pointer_field_" + name, "temporal", "check", expected,
             _TABLE + """struct Pair: a,b *Table
wrap(t *Table) Holder: Holder{t}
finish(h Holder) uses alloc: h.p.close()
first(h Pair) uses alloc: h.a.close()
inspect(t,u *Table,b bool) uses alloc panic:
 text=t.rows[0].text
 """ + action + "\n _=text.len\n", selfhost_strict=True)
        for name, expected, action in (
            ("close", "err:E130", "h=Holder{t}; h.p.close()"),
            ("factory", "err:E130", "h=wrap(t); h.p.close()"),
            ("temporary", "err:E130", "Holder{t}.p.close()"),
            ("temporary_call", "err:E130", "wrap(t).p.close()"),
            ("parameter_rebind", "err:E130", "u=t; h=Holder{u}; h.p.close()"),
            ("pointer_choice", "err:E130", "h=Holder{if b: t else: u}; h.p.close()"),
            ("deref", "err:E130", "h=Holder{t}; q=&h; (*q).p.close()"),
            ("helper", "err:E130", "h=Holder{t}; finish(h)"),
            ("grow", "err:E130", "h=Holder{t}; h.p.grow()"),
            ("copy", "err:E130", "h=Holder{t}; a=h; h.p=u; a.p.close()"),
            ("selected", "err:E130", "h=Pair{b=t a=u}; h.b.close()"),
            ("sibling", "pass", "h=Pair{b=t a=u}; h.a.close()"),
            ("forwarded", "err:E130", "h=Pair{t u}; first(h)"),
            ("forwarded_sibling", "pass", "h=Pair{u t}; first(h)"),
            ("conditional", "err:E130", "h=if b: Holder{t} else: Holder{u}; h.p.close()"),
            ("branch", "err:E130", "h=Holder{t}; if b { h.p=u }; h.p.close()"),
            ("loop", "err:E130", "h=Holder{u}; for i..2 { if b: h=Holder{t} }; h.p.close()"),
            ("replace", "pass", "h=Holder{t}; h.p=u; h.p.close()"),
            ("copy_slot", "err:E130", "h=Pair{u t}; h.a=h.b; h.a.close()"),
            ("self", "err:E130", "h=Holder{t}; h=Holder{h.p}; h.p.close()"),
            ("write_alias", "err:E130", "h=Holder{u}; q=&h; q.p=t; q.p.close()"),
            ("read", "pass", "h=Holder{t}; _=h.p.rows.len"),
        )
    ],
    Case(
        "owner_pointer_field_local", "temporal", "check", "err:E130",
        """import std/vec
struct Table: rows vec.Vec<uint>
Table.close() uses alloc: rows.close()
struct Holder: p *Table
f() uses alloc panic:
 t=Table{vec.new<uint>()}
 p=&t.rows[0]
 h=Holder{&t}
 h.p.close()
 _=*p
""", selfhost_strict=True,
    ),
    *[
        Case("owner_nested_" + name, "temporal", "check", expected,
             _TABLE + """struct Nest: tag byte, a,b Holder
struct Outer: x,y Nest
wrap(t,u *Table) Nest: Nest{tag=0 b=Holder{u} a=Holder{t}}
pick(t,u *Table,b bool) Nest: if b: Nest{0 Holder{u} Holder{t}} else: Nest{0 Holder{t} Holder{u}}
reset(n *Nest,t *Table): n.b.p=t
finish(h Holder) uses alloc: h.p.close()
first(n Nest) uses alloc: n.a.p.close()
inspect(t,u,v *Table,b bool,other *Holder) uses alloc panic:
 text=t.rows[0].text
 n=Nest{b=Holder{u} a=Holder{t} tag=7}
 """ + action + "\n _=text.len\n", selfhost_strict=True)
        for name, expected, action in (
            ("selected", "err:E130", "n.a.p.close()"),
            ("factory", "err:E130", "x=wrap(u=u t=t); x.a.p.close()"),
            ("factory_sibling", "pass", "x=wrap(t,u); x.b.p.close()"),
            ("factory_branch", "err:E130", "x=pick(t,u,b); x.b.p.close()"),
            ("temporary", "err:E130", "wrap(t,u).a.p.grow()"),
            ("temporary_copy", "err:E130", "x=wrap(t,u).a; x.p.close()"),
            ("temporary_pointer", "err:E130", "p=wrap(t,u).a.p; p.close()"),
            ("deref", "err:E130", "q=&n; (*q).a.p.close()"),
            ("address", "err:E130", "q=&n.a; r=q; r.p.close()"),
            ("address_sibling", "pass", "q=&n.b; q.p.close()"),
            ("address_update", "err:E130", "q=&n.b; q.p=t; n.b.p.close()"),
            ("address_clear", "pass", "q=&n.a; q.p=u; n.a.p.close()"),
            ("address_choice", "err:E130", "q=if b: &n.a else: &n.b; q.p.close()"),
            ("address_join", "err:E130", "q=&n.a; if b { q=&n.b }; q.p=u; n.a.p.close()"),
            ("setter", "err:E130", "reset(&n,t); n.b.p.close()"),
            ("setter_clear", "pass", "n.b.p=t; reset(&n,v); n.b.p.close()"),
            ("forward", "err:E130", "first(n)"),
            ("forward_sibling", "pass", "first(wrap(u,t))"),
            ("forward_part", "err:E130", "finish(n.a)"),
            ("forward_part_ok", "pass", "finish(n.b)"),
            ("nested_copy", "err:E130", "x=Outer{wrap(v,u) n}; x.y.a.p.close()"),
            ("loop", "err:E130", "for i..2 { if b: n.b=Holder{t} }; n.b.p.close()"),
            ("sibling", "pass", "n.b.p.close()"),
            ("set_leaf", "err:E130", "n.b.p=t; n.b.p.close()"),
            ("clear_leaf", "pass", "n.a.p=v; n.a.p.close()"),
            ("keep_other", "err:E130", "n.b=Holder{v}; n.a.p.close()"),
            ("copy_field", "err:E130", "n.b=n.a; n.b.p.close()"),
            ("replace_field", "pass", "n.a=n.b; n.a.p.close()"),
            ("copy_value", "err:E130", "m=n; n.a.p=v; m.a.p.close()"),
            ("project", "err:E130", "h=n.a; n.a=Holder{v}; h.p.close()"),
            ("self", "err:E130", "n.a=Holder{n.a.p}; n.a.p.close()"),
            ("join", "err:E130", "if b { n.a.p=v }; n.a.p.close()"),
            ("join_sibling", "pass", "if b { n.a.p=v }; n.b.p.close()"),
            ("join_clear", "pass", "if b { n.a.p=u } else { n.a=Holder{v} }; n.a.p.close()"),
            ("param_join", "err:E130", "if b { other=&n.a }; other.p=u; n.a.p.close()"),
            ("param_loop", "err:E130", "while b { other=&n.a; break }; other.p=u; n.a.p.close()"),
            ("param_whole", "err:E130", "if b { other=&n.a }; *other=Holder{u}; n.a.p.close()"),
            ("param_definite", "pass", "other=&n.a; other.p=u; n.a.p.close()"),
            ("param_both", "pass", "if b { other=&n.a } else { other=&n.a }; other.p=u; n.a.p.close()"),
            ("param_return", "pass", "if b { other=&n.a } else { return }; other.p=u; n.a.p.close()"),
        )
    ],
    *[
        Case("owner_nested_indexed_close_" + name, "temporal", "check", expected,
             """struct Cell: n uint
Cell.close(): n=0
struct Bin: items Cell[2]
struct Row: ptr *Bin, opt ?*Bin, own Cell
inspect(h """ + ty + """,i uint) ?uint uses panic:
 """ + path + """.close()
 1
""", must_contain=detail, selfhost_strict=True)
        for name, ty, path, expected, detail in (
            ("dynamic", "*Bin[2]", "(*h)[i].items[1]", "err:E123", ("dynamically indexed owning element",)),
            ("borrowed", "[]Bin", "h[0].items[1]", "err:E123", ("element of borrowed slice",)),
            ("fixed", "*Bin[2]", "(*h)[0].items[1]", "pass", ()),
            ("indirect", "[]Row", "h[0].ptr.items[1]", "pass", ()),
            ("optional", "[]Row", "h[0].opt?.items[1]", "pass", ()),
            ("optional_dynamic", "[]Row", "h[0].opt?.items[i]", "err:E123", ("dynamically indexed owning element",)),
            ("tuple", "[](Bin,Cell)", "h[0].0.items[1]", "err:E123", ("element of borrowed slice",)),
            ("tuple_ptr", "[](*Bin,Cell)", "h[0].0.items[1]", "pass", ()),
            ("immediate", "[](*Cell,Cell)", "h[0].0", "err:E123", ("element of borrowed slice",)),
        )
    ],
    *[
        Case("owner_projection_" + name, "temporal", "check", expected,
             _TABLE + """struct Many: a,b Table
install(a,b *Table) uses alloc: a.rows.push(Row{b.data.as_str()})
forward(a,b *Table) uses alloc: install(a,b)
read(a,b *Table) uses alloc { _=b.data.len; a.rows.push(Row{""}) }
Table.take(b *Table) uses alloc: rows.push(Row{b.data.as_str()})
struct Link: p *Table
struct Links: a,b Link
pass_ptr(t *Table) *Table: t
relay(t *Table) *Table { p=t; p }
get(m *Many) *Table: &m.b
get_link(l Link) *Table: l.p
get_ref(l *Link) *Table: l.p
local(m *Many) *Table { p=&m.b; p }
typed(m *Many) *Table { p *Table=&m.b; return p }
fallible(m *Many) *Table!bad: &m.b
read_link(a,b *Link) uses alloc { a.p.grow(); _=b.p.rows.len }
inspect(top *Many,t,u *Table,b bool,links *Links)!bad uses alloc panic:
 """ + action + "\n", selfhost_strict=True)
        for name, expected, action in (
            ("alias", "err:E123", "q=&top.a; q.close(); top.a.close()"),
            ("sibling", "pass", "q=&top.a; q.close(); top.b.close()"),
            ("read_sibling", "pass", "top.a.data.close(); _=top.a.rows.len"),
            ("read_closed", "err:E123", "top.a.data.close(); _=top.a.data.len"),
            ("copy", "err:E123", "h=Holder{&top.a}; q=h.p; q.data.close(); top.a.close()"),
            ("copy_other", "pass", "h=Holder{&top.a}; q=h.p; q.data.close(); top.a.rows.close()"),
            ("indirect", "err:E123", "h=Holder{&top.a}; h.p.data.close(); top.a.data.close()"),
            ("indirect_sibling", "pass", "h=Holder{&top.a}; h.p.data.close(); _=h.p.rows.len"),
            ("twice", "err:E123", "h=Holder{&top.a}; r=&h.p.data; r.close(); top.a.data.close()"),
            ("twice_sibling", "pass", "h=Holder{&top.a}; r=&h.p.data; r.close(); top.a.rows.close()"),
            ("addr", "err:E123", "q=&top.a; r=&q.data; r.close(); _=top.a.data.len"),
            ("addr_sibling", "pass", "q=&top.a; r=&q.data; r.close(); _=top.a.rows.len"),
            ("choice", "err:E123", "h=if b: Holder{&top.a} else: Holder{&top.b}; h.p.close(); top.a.close()"),
            ("shared", "err:E130", "text=top.a.rows[0].text; top.b.close(); _=text.len"),
            ("store", "err:E130", "install(t,u); u.close(); _=t.rows[0].text.len"),
            ("store_grow", "err:E130", "forward(t,u); u.grow(); _=t.rows[0].text.len"),
            ("store_recv", "err:E130", "t.take(u); u.close(); _=t.rows[0].text.len"),
            ("store_ok", "pass", "read(t,u); u.close(); _=t.rows[0].text.len"),
            ("store_self", "err:E132", "install(&top.a,&top.b)"),
            ("store_sibling", "pass", "read(&top.a,&top.b)"),
            ("named", "pass", "l=&top.a; r=&top.b; read(l,r)"),
            ("named_same", "err:E132", "l=&top.a; r=&top.a; read(l,r)"),
            ("named_rebind", "err:E132", "l=&top.a; r=&top.b; if b { l=r }; read(l,r)"),
            ("named_branch", "pass", "l=&top.a; r=&top.b; if b { r=&top.b }; read(l,r)"),
            ("named_loop", "err:E132", "l=&top.a; r=&top.b; while b { l=&top.b; break }; read(l,r)"),
            ("named_store", "err:E132", "l=&top.a; r=&top.b; install(l,r)"),
            ("pass_ptr", "err:E123", "q=pass_ptr(&top.a); q.data.close(); top.a.data.close()"),
            ("relay", "pass", "q=relay(&top.a); q.close(); top.b.close()"),
            ("rebind_call", "err:E123", "q=&top.a; if b { q=relay(&top.b) }; q.close(); top.b.close()"),
            ("select_call", "err:E123", "q=if b: &top.a else: pass_ptr(&top.b); q.data.close(); top.b.data.close()"),
            ("get", "err:E123", "q=get(top); q.close(); top.b.close()"),
            ("get_other", "pass", "q=get(top); q.close(); top.a.close()"),
            ("get_field", "err:E123", "q=get_link(Link{&top.b}); q.data.close(); top.b.data.close()"),
            ("get_ref", "err:E123", "l=Link{&top.b}; q=get_ref(&l); q.data.close(); top.b.data.close()"),
            ("get_try", "err:E123", "q=fallible(top)?; q.data.close(); top.b.close()"),
            ("get_try_sibling", "pass", "q=fallible(top)?; q.data.close(); top.a.close()"),
            ("get_branch", "err:E123", "q=&top.a; if b {q=get(top)}; q.close(); top.b.close()"),
            ("returned_local", "err:E123", "q=local(top); q.close(); top.b.close()"),
            ("returned_local_sibling", "pass", "q=local(top); q.close(); top.a.close()"),
            ("returned_typed", "err:E123", "q=&top.a; if b { q=typed(top) }; q.data.close(); top.b.data.close()"),
            ("returned_typed_sibling", "pass", "q=typed(top); q.data.close(); top.a.close()"),
            ("named_shared", "err:E132", "l=&links.a; r=&links.b; read_link(l,r)"),
        )
    ],
    # Distinct receivers keep the nested pointer chain valid at every depth.
    Case("owner_pointer_iface_nested", "temporal", "check", "pass",
         """struct Leaf: n uint
struct Select: id uint
Select.pick(p const *Leaf) const *Leaf: p
iface Pick: pick(p const *Leaf) const *Leaf
read(""" + ",".join(f"r{i}" for i in range(32)) + " Pick,p const *Leaf) uint: "
         + "".join(f"r{i}.pick(" for i in range(32)) + "p" + " as const *Leaf)" * 32 + ".n\n"),
    *[
        Case("owner_vector_replacement_" + name, "temporal", "check", expected,
             """import std/vec
struct Table: a vec.Vec<str>, b vec.Vec<""" + item + """>, """ + extra + """
make(t const *Table) Table uses alloc:
 result=Table{}
 result.a.extend_slice(t.a.as_const_slice())
 if t.a.len>0: result.a.push(t.a[0])
 """ + body + "\n", selfhost_strict=True)
        for name, item, extra, body, expected in (
            ("array", "str", "x [2]uint", "result.b=vec.new<str>()\n result", "pass"),
            ("bytes", "byte", "x [2]uint", "view=result.b.as_const_slice()\n _=view.len\n result.b=vec.new<byte>()\n Table{}", "pass"),
            ("wide", "str", ",".join(f"v{i}" for i in range(28)) + " uint", "result.b=vec.new<str>()\n result", "pass"),
            ("stale", "str", "x [2]uint", "view=result.b.as_const_slice()\n result.b=vec.new<str>()\n _=view.len\n Table{}", "err:E130"),
        )
    ],
    # A local result keeps its receiver alive through the last read.
    Case("owner_pointer_receiver_nested", "temporal", "check", "err:E130",
         """struct Leaf: n uint, link *Leaf
Leaf.next() *Leaf: link
read(p,q *Leaf) uint:
 r=p""" + ".next()" * 32 + """
 p.link=q
 r.n
""", selfhost_strict=True),
    Case("owner_pointer_receiver_nested_try", "temporal", "check", "pass",
         """struct Leaf: n uint, link *Leaf
Leaf.next() *Leaf!bad: link
read(p *Leaf) uint!bad:
 r=p""" + ".link.next()?" * 24 + """
 r.n
"""),
    # The fallback borrows its storage only when the optional payload expects a view.
    *(
        Case("coalesce_view_array_" + label, "temporal", "check", result, f"""
main():
 source int[2]
 override ?{ty}=none
 selected=override ?? source
 source[0]=7
 _=selected[0]
""", selfhost_strict=True)
        for label, ty, result in (
            ("slice", "const []int", "err:E130"),
            ("copy", "int[2]", "pass"),
        )
    ),
    Case("coalesce_view_nested", "temporal", "check", "err:E130", """import std/str
main() uses alloc:
 use source=str.buf_new()
 first ?str=none
 second ?str=none
 text=first ?? (second ?? source)
 source.push("x")
 _=text.len
""", selfhost_strict=True),
    Case("coalesce_view_vector", "temporal", "check", "err:E130", """import std/vec
main() uses alloc:
 use source=vec.new<int>()
 override ?const []int=none
 items=override ?? source
 source.push(1)
 _=items.len
""", selfhost_strict=True),
    *(
        Case("coalesce_view_call_" + dst, "temporal", "check", result, f"""import std/str
append(dst *str.Buf,text str) uses alloc: dst.push(text)
main() uses alloc:
 use source=str.buf_new()
 use other=str.buf_new()
 override ?str=none
 append(&{dst},override ?? source)
""", selfhost_strict=True)
        for dst, result in (("source", "err:E132"), ("other", "pass"))
    ),
    # Inline arrays keep the view with its row across moves and indexed stores.
    *(
        Case("nested_array_borrow_" + label, "temporal", "check", result, f"""import std/str
struct Row: b str.Buf, view str
struct Page: tag uint, rows Row[2]
Row.grow() uses alloc: b.reserve(64)
read(i uint) uses alloc:
 r=Row{{b=str.buf_from("abc") view=""}}
 r.view=r.b.as_str()
 use a={init}
 {update}
 _={row}.view[0]
""", selfhost_strict=True)
        for label, init, update, row, result in (
            ("matrix", "[[r]]", "a[0][0].b.reserve(64)", "a[0][0]", "err:E130"),
            ("record", '[Page{tag=1 rows=[Row{b=str.buf_new() view=""},r]}]',
             "a[0].rows[1].grow()", "a[0].rows[1]", "err:E130"),
            ("store", '[[Row{b=str.buf_new() view=""}]]',
             "a[0][0]=r\n a[0][0].b.reserve(64)", "a[0][0]", "err:E130"),
            ("unknown", '[Row{b=str.buf_new() view=""},Row{b=str.buf_new() view=""}]',
             "a[i]=r\n a[1].b.reserve(64)", "a[1]", "err:E130"),
            ("sibling", '[Row{b=str.buf_new() view=""},r]', "a[0].b.reserve(64)", "a[1]", "pass"),
            ("refresh", "[[r]]", 'a[0][0].grow()\n a[0][0].view="ok"', "a[0][0]", "pass"),
            *(
                ("wide_" + name, "[" + ",".join(['Row{b=str.buf_new() view=""}'] * 17) + "]",
                 'a[i]=r\n a[i].b.reserve(64)\n a[7].view="ok"', row, result)
                for name, row, result in (("refresh", "a[7]", "pass"), ("neighbor", "a[8]", "err:E130"))
            ),
        )
    ),
    *[
        Case(
            "enum_view_" + label, "temporal", "check", expected,
            f"""struct Page: buf Vec<byte>, part []byte
enum Packet: Left(Page, Page), Right(Page, Page)
main() uses alloc:
 p = Page{{}}
 p.part = p.buf.as_slice()
 packet = Packet.{ctor}
 match packet:
  Left(_, item) | Right(item, _):
   item.buf.reserve(1)
   _ = item.part.len
""",
            selfhost_strict=True,
        )
        for label, ctor, expected in (
            ("first", "Left(Page{}, p)", "err:E130"),
            ("second", "Right(p, Page{})", "err:E130"),
            ("ignored", "Left(p, Page{})", "pass"),
        )
    ],
    Case(
        "enum_view_nested_temporary", "temporal", "check", "err:E130",
        """struct Page: buf Vec<byte>, part []byte
enum Item: Data(key uint, page Page)
enum Bundle: Wrap(Item)
main() uses alloc:
 p = Page{}
 p.part = p.buf.as_slice()
 match Bundle.Wrap(Item.Data(page=p, key=2)):
  Wrap(item):
   match item:
    Data(_, p):
     p.buf.reserve(1)
     _ = p.part.len
""",
        selfhost_strict=True,
    ),
]
