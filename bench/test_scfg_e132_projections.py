"""Check which parts of a copied record can be observed by the callee."""


def indexed_row_outputs():
    decl = """import std/vec
struct Row: name str,n uint
struct Table: rows Vec<Row>
slot(t *Table) uint uses alloc:
 t.rows.push(Row{})
 0
"""
    store = decl + """take(t *Table,r Row,p *uint) uses alloc:
 t.rows.clear()
 *p=r.n
f(t *Table) uses alloc:
 result uint=0
"""
    for label, args, conflict in (
        ("local_address", "t,t.rows[0],&result", False),
        ("named", "p=&result,t=t,r=t.rows[0]", False),
        ("indexed_address", "t,t.rows[0],&t.rows[slot(t)].n", (20, ("E130", 20))),
        ("retained_address", "t,t.rows[0],&t.rows[0].n", True),
    ):
        yield "indexed_row_" + label, store + f" take({args})\n", conflict
    payload = store.replace("*p=r.n", "*p=r.n+(r.name[0] as uint)")
    yield "indexed_row_backing", payload + " take(t,t.rows[0],&result)\n", True
    duplicate = store.replace("p *uint", "p,q *uint").replace("*p=r.n", "*p=r.n\n *q=r.n")
    yield "indexed_row_duplicate", duplicate + " take(t,t.rows[0],&result,&result)\n", True
    array = store.replace("p *uint", "p *uint[2]").replace("*p=r.n", "(*p)[0]=r.n")
    array = array.replace("result uint=0", "result uint[2]")
    yield "indexed_row_array", array + " take(t,t.rows[0],&result)\n", False
    shared = array.replace("p *uint[2]", "p *uint[2],q *uint")
    shared = shared.replace("(*p)[0]=r.n", "(*p)[0]=r.n\n *q=r.n")
    shared += " saved=&result[0]\n take(t,t.rows[0],&result,saved)\n"
    yield "indexed_row_array_interior", shared, True
    for label, dest, conflict in (("same", "result", True), ("separate", "other", False)):
        yield "indexed_row_saved_" + label, duplicate + (
            f" other uint=0\n saved=&{dest}\n take(t,t.rows[0],saved,&result)\n"
        ), conflict


def indexed_scalar_rows():
    yield from indexed_row_outputs()
    row = """import std/vec
struct Row: name str,n uint
struct Table: rows Vec<Row>,n uint
"""
    pre = row + """take(t *Table,r Row,k uint) uint uses alloc:
 t.rows.clear()
 r.n+k
bump(t *Table) uint uses alloc:
 t.rows.push(Row{})
 0
f(t *Table,i uint) uint uses alloc:
"""
    for label, args, conflict in (
        ("row", "t,t.rows[i],i", False),
        ("named", "r=t.rows[i],t=t,k=0", False),
        ("projected", "t,t.rows[t.n],t.n", False),
        ("later_write", "t,t.rows[i],bump(t)", True),
        ("early_write", "k=bump(t),t=t,r=t.rows[i]", True),
        ("index_write", "t,t.rows[bump(t)],i", (9, ("E130", 2))),
    ):
        yield "indexed_" + label, pre + f" take({args})\n", conflict

    for label, body in (
        ("bytes", "r.n+r.name[0] as uint"),
        ("length", "r.n+r.name.len"),
        ("forward", "r.n+observe(r)"),
        ("defer", "defer { _=observe(r) }\n r.n"),
        ("conditional", "if t.n>0: r.n else: r.name.len"),
    ):
        yield "indexed_" + label, row + f"""observe(r Row) uint: r.name.len
take(t *Table,r Row) uint uses alloc:
 t.rows.clear()
 {body}
f(t *Table) uint uses alloc:
 take(t,t.rows[0])
""", True
    yield "indexed_address", row + """take(t *Table,r const *Row) uint uses alloc:
 t.rows.clear()
 r.n
f(t *Table) uint uses alloc:
 take(t,&t.rows[0])
""", True
    yield "indexed_other_alias", row + """take(t,u *Table,r Row) uint uses alloc:
 t.rows.clear()
 u.rows.clear()
 r.n
f(t *Table) uint uses alloc:
 take(t,t,t.rows[0])
""", True

    duo = row + """take(t *Table,r,s Row) uint uses alloc:
 t.rows.clear()
 r.n+s.name.len
f(t *Table,v Row) uint uses alloc:
"""
    for label, args, conflict in (
        ("first", "t,t.rows[0],v", False),
        ("second", "t,v,t.rows[0]", True),
        ("both", "t,t.rows[0],t.rows[0]", True),
        ("named_second", "s=t.rows[0],r=v,t=t", True),
    ):
        yield "indexed_role_" + label, duo + f" take({args})\n", conflict


def scalar_reads():
    if __package__:
        from .test_scfg_e132_record_readers import record_readers
        from .test_scfg_e132_retained_text import retained_text_backings
    else:
        from test_scfg_e132_record_readers import record_readers
        from test_scfg_e132_retained_text import retained_text_backings
    yield from record_readers()
    yield from retained_text_backings()
    yield from string_lengths()
    yield from indexed_scalar_rows()
    prelude = """struct View: data str,n uint
"""
    values = """f(dst bytes,s str) uint:
 r=View{dst[..] as str,7}
 safe=View{s,8}
"""
    stamp = """stamp(dst bytes,v,w View) uint:
 dst[0]=65
 v.n+(w.data[0] as uint)
"""
    for name, args, conflict in (
        ("scalar", "dst,r,safe", False),
        ("observed", "dst,safe,r", True),
        ("both", "dst,r,r", True),
        ("named", "w=safe,dst=dst,v=r", False),
        ("named_observed", "w=r,dst=dst,v=safe", True),
        ("literal", "dst,View{dst[..] as str,9},safe", True),
    ):
        yield "projection_" + name, prelude + stamp + values + f" stamp({args})\n", conflict
    for name, body, conflict in (
        ("scalar_local", "v.n", False),
        ("forward", "v.n+keep(v)", True),
        ("guard", "if v.n==0: 0 else: v.data.len", True),
        ("field", "v.n+(v.data[0] as uint)", True),
        ("length", "v.n+v.data.len", True),
        ("store", "\n _=keep(v)\n v.n", True),
        ("defer", "\n defer { _=keep(v) }\n v.n", True),
    ):
        fn = "keep(v View) uint: v.data.len\nstamp(dst bytes,v View) uint:\n dst[0]=65\n "
        yield "projection_" + name, prelude + fn + body + "\n" + values + " stamp(dst,r)\n", conflict
    yield "projection_nested", prelude + """take(v View,i uint) uint: v.n+i
bump(dst bytes) uint:
 dst[0]=65
 0
""" + values + " take(r,bump(dst))\n", True
    yield "projection_inline", prelude + """struct Wrap: view View,tag uint
stamp(dst bytes,v Wrap) uint:
 dst[0]=65
 v.view.n+v.tag
""" + values + " w=Wrap{r,1}\n stamp(dst,w)\n", False

    operands = prelude + """pick(n uint,w View) uint: n+w.data.len
load(p const *uint) uint: *p
stamp(dst bytes,v,w View) uint:
 dst[0]=65
 """
    for name, body, conflict in (
        ("index", "dst[v.n+1]=0\n w.data[v.n] as uint", False),
        ("slice", "dst[v.n..v.n+1].len", False),
        ("range", "for i in v.n..v.n+2: dst[i]=0\n 0", False),
        ("named", "pick(w=w,n=v.n)", False),
        ("local", "i uint=v.n\n j=v.n+i\n dst[0]=v.n as byte\n j", False),
        ("indexed_view", "v.data[v.n] as uint", True),
        ("bound_view", "dst[..v.data.len].len", True),
        ("range_view", "for i..v.data.len: dst[i]=0\n v.n", True),
        ("forward", "pick(w=v,n=v.n)", True),
        ("address", "load(&v.n)", True),
        ("stored_view", "i=v.data.len\n i+v.n", True),
    ):
        yield "projection_operand_" + name, operands + body + "\n" + values + " stamp(dst,r,safe)\n", conflict

    forward = prelude + """scalar(v View) uint: v.n
chain(v View) uint: later(v)
later(v View) uint: scalar(v)+v.n
read(v View) uint: v.data.len
choose(a,b View) uint: scalar(a)+read(b)
cycle(v View) uint: if v.n==0: 0 else: cycle(v)
stamp(dst bytes,v,w View) uint:
 dst[0]=65
 """
    for name, body, conflict in (
        ("chain", "chain(v)+scalar(v)", False),
        ("named", "choose(b=w,a=v)", False),
        ("other", "choose(b=v,a=w)", True),
        ("mixed", "chain(v)+read(v)", True),
        ("cycle", "cycle(v)", True),
        ("indirect", "cb fn(View) uint=scalar\n cb(v)", True),
    ):
        yield "projection_chain_" + name, forward + body + "\n" + values + " stamp(dst,r,safe)\n", conflict

    yield "projection_pointer", """struct Item: n uint
struct View: ptr *Item,n uint
stamp(dst *Item,v View) uint:
 dst.n=1
 v.ptr.n+v.n
f(dst *Item) uint:
 r=View{dst,7}
 stamp(dst,r)
""", True
    yield "projection_slot", prelude + """stamp(dst *uint,v View) uint:
 *dst=1
 v.n
f(s str) uint:
 r=View{s,7}
 stamp(&r.n,r)
""", True
    default = prelude + """stamp(dst bytes,v View,i uint=7) uint:
 dst[0]=65
 v.n+i
""" + values
    yield "projection_default", default + " stamp(dst,r)\n", True
    yield "projection_explicit", default + " stamp(dst,r,r.n)\n", False
    yield "projection_explicit_named", default + " stamp(i=7,v=r,dst=dst)\n", False
    read = default.replace("v.n+i", "v.data.len+i")
    yield "projection_explicit_read", read + " stamp(dst,r,7)\n", True
    yield "projection_addr", prelude + """stamp(dst bytes,v View) byte:
 dst[0]=65
 trust { *(v.n as *byte) }
f(dst bytes) byte:
 r=View{dst[..] as str,trust { dst.ptr as uint }}
 stamp(dst,r)
""", True

    if __package__:
        from .test_scfg_e132_words import word_siblings
    else:
        from test_scfg_e132_words import word_siblings
    yield from word_siblings()
    receiver = prelude + """struct Host: id uint
stamp(dst bytes,v View,h *Host) uint:
 dst[0]=65
 v.n+h.id
Host.f(dst bytes) uint:
 r=View{dst[..] as str,7}
 stamp(dst,r,self)
"""
    yield "projection_self", receiver, False
    yield "projection_self_read", receiver.replace("v.n+h.id", "v.data.len+h.id"), True

    method = prelude + """struct Host: data byte[8]
Host.stamp(v View) uint:
 data[0]=65
 v.n
f(h *Host) uint:
 r=View{h.data[..] as str,7}
 h.stamp(r)
"""
    yield "projection_method", method, False
    yield "projection_method_read", method.replace(" v.n", " v.n+v.data.len"), True
    direct = method.replace("data byte[8]", "data byte[8], view View")
    yield "projection_method_field", direct.replace("h.stamp(r)", "h.stamp(h.view)"), True

    pad = ",".join(f"p{i}" for i in range(64))
    head = f"stamp(dst bytes,{pad} uint,v,w View) uint:\n dst[0]=65\n v.n+w.data.len\n"
    for name, args, overlap in (("wide", "r,safe", False), ("wide_read", "safe,r", True)):
        call = " stamp(dst," + "0," * 64 + args + ")\n"
        yield "projection_" + name, prelude + head + values + call, overlap

    yield "projection_enum", """enum E: A,B
struct View: data str,n uint
E.stamp(dst bytes,v View) uint:
 dst[0]=65
 v.n
f(h *E,dst bytes) uint:
 r=View{dst[..] as str,7}
 h.stamp(dst,r)
""", True

    saved = """struct View: data *uint,n uint
View.ptr() *View: self
stamp(p *View,v View) uint:
 p.n=1
 *p.data=2
 v.n
f() uint:
 x=3
 r=View{&x,7}
 p=r.ptr()
 stamp(p,r)
"""
    yield "projection_implicit_borrow", saved, True
    yield "projection_explicit_borrow", saved.replace("r.ptr()", "&r"), True

    operand = """stamp(dst bytes,v View,i uint) uint:
 dst[0]=65
 v.n+i
"""
    for name, args, conflict in (
        ("sibling", "dst,r,r.n", False),
        ("named_sibling", "i=r.n,v=r,dst=dst", False),
        ("stored_view", "dst,r,r.data.len", True),
        ("indexed_view", "dst,r,r.data[0] as uint", True),
    ):
        yield "projection_" + name, prelude + operand + values + f" stamp({args})\n", conflict
    reads = operand.replace("v.n+i", "v.n+i+v.data.len")
    yield "projection_sibling_read", prelude + reads + values + " stamp(dst,r,r.n)\n", True

    meta = "struct Meta: tag uint\n" + prelude
    args = values + " m=Meta{9}\n"
    yield "projection_other_local", meta + operand + args + " stamp(dst,r,m.tag)\n", False
    yield "projection_other_named", meta + operand + args + " stamp(i=m.tag,v=r,dst=dst)\n", False
    yield "projection_other_read", meta + reads + args + " stamp(dst,r,m.tag)\n", True
    yield "projection_other_pointer", meta + operand + args + " p=&m\n stamp(dst,r,p.tag)\n", True
    yield "projection_other_address", meta + operand + args + " p=&m\n stamp(dst,r,m.tag)\n", True
    make = "make(dst bytes) Meta:\n dst[0]=66\n Meta{9}\n"
    yield "projection_other_call", meta + make + operand + values + " stamp(dst,r,make(dst).tag)\n", True

    yield from scalar_aggregates()
    yield from scalar_branches()
    yield from with_read()
    view = """struct Row: data const []byte,n uint
see(r *Row,v const []byte) uint: r.n+v.len
f(r *Row) uint:
"""
    yield "view_field", view + " see(r,r.data)\n", False
    yield "view_field_named", view + " see(v=r.data,r=r)\n", False
    for name, body in (
        ("store", "r.data=v"),
        ("deferred", "defer { r.n++ }"),
        ("relay", "change(r)"),
    ):
        writer = "change(r *Row): r.n++\n" + view.replace(" r.n+v.len", "\n " + body + "\n v.len")
        yield "view_field_" + name, writer + " see(r,r.data)\n", True
    yield "view_field_indirect", view + " op=see\n op(r,r.data)\n", True
    yield "view_field_pointer", view.replace("[]byte", "[]*uint") + " see(r,r.data)\n", True
    yield "view_field_mutable", view.replace("const []byte", "bytes") + " see(r,r.data)\n", True
    third = view.replace("v const []byte", "v const []byte,other *Row").replace("r.n+", "r.n+other.n+")
    yield "view_field_third", third + " see(r,r.data,r)\n", True
    if __package__:
        from .test_scfg_e132_mutable_fields import mutable_sibling_fields
    else:
        from test_scfg_e132_mutable_fields import mutable_sibling_fields
    yield from mutable_sibling_fields()


def scalar_aggregates():
    setup = """struct Row: s str,n uint
struct Count: s str,n uint
put(dst bytes,r Row) uint:
 if dst.len==0: return 0
 dst[0]=65
"""
    caller = """f(dst bytes,n uint) uint:
 a=Row{dst[..] as str,n}
 put(dst,a)
"""
    for name, expr, read, conflict in (
        ("named", 'Count{n=r.n s=""}', "t.n", False),
        ("array", "[r.n]", "t[0]", False),
        ("nested", '[Count{"",r.n+1}]', "t[0].n", False),
        ("field_view", "Count{r.s,r.n}", "t.s.len", True),
        ("field_length", 'Count{"",r.s.len}', "t.n", True),
        ("array_view", "[r.s]", "t[0].len", True),
        ("array_pointer", "[&r.n]", "*t[0]", True),
    ):
        yield "aggregate_" + name, setup + f" t={expr}\n {read}\n" + caller, conflict


def scalar_branches():
    setup = """struct Row: s str,n uint
put(dst bytes,r Row) uint:
 if dst.len==0: return 0
 dst[0]=65
"""
    caller = """f(dst bytes) uint:
 a=Row{dst[..] as str,1}
 put(dst,a)
"""
    for name, expr, conflict in (
        ("fallback", "x ?uint=none\n x??r.n", False),
        ("fallback_view", "x ?uint=none\n x??r.s.len", True),
        ("match", "match r.n {0: 1,_: 2}", False),
        ("match_expr", "k=match r.n {0: r.n,_: 2}\n k", False),
        ("match_view", "match r.n {0: 1,_: r.s.len}", True),
        ("match_expr_view", "k=match r.n {0: r.s.len,_: 2}\n k", True),
        ("match_input", "match r.s.len {0: 1,_: r.n}", True),
    ):
        yield "scalar_" + name, setup + " " + expr + "\n" + caller, conflict


def with_read():
    setup = """struct Tree: key str,count uint
struct View: tree *Tree
change(use v *View) *Tree { tree.key=""; tree }
Tree.touch() bool { count++; true }
read(use v *View,name str) bool:
 with tree
"""
    caller = """ key==name
outer(v *View) bool:
 read(v,v.tree.key)
"""
    yield "with_key", setup + caller, False
    yield "with_computed", setup.replace("with tree", "with change(v)") + caller, True
    for name, write in (
        ("assign", 'key=""'),
        ("inc", "count++"),
        ("defer", 'defer { key="" }'),
        ("method", "if tree.touch(): return true"),
        ("address", 'p=&key; *p=""'),
    ):
        yield "with_" + name, setup + " " + write + "\n" + caller, True
    copy = """struct Tree: key str
struct View: tree Tree
read(use v *View,name str) bool:
 with tree
"""
    yield "with_copy", copy + caller, False
    yield "with_borrow", copy.replace("with tree", "with &tree") + caller, False
    yield from typed_reads()
    yield from pointer_field_copies()


def typed_reads():
    setup = """import std/vec
struct Row: name str
struct View: rows Vec<Row>,names Vec<str>
change(v *View) *Row { v.rows[0].name=""; &v.rows[0] }
see(v *View,name str) bool:
"""
    caller = """ f.name==name
outer(v *View) bool:
 see(v,v.names[0])
"""
    for name, binding, conflict in (
        ("const", "f const *Row=&v.rows[0]", False),
        ("mutable", "f *Row=&v.rows[0]", False),
        ("initializer", "f *Row=change(v)", True),
        ("write", 'f *Row=&v.rows[0]; f.name=""', True),
        ("defer", 'f *Row=&v.rows[0]; defer { f.name="" }', True),
    ):
        yield "typed_read_" + name, setup + " " + binding + "\n" + caller, conflict


def string_lengths():
    batch = """import std/vec
struct Batch: names vec.Vec<str>, sizes vec.Vec<uint>
"""
    helper = """save(b *Batch,s str) uses alloc: b.sizes.push(s.len)
"""
    probe = """probe(b *Batch) uses alloc:
 s=b.names[0]
 save(b,s)
"""
    yield "string_length", batch + helper + probe, False
    named = probe.replace("save(b,s)", "save(s=s,b=b)")
    relay = helper.replace("s.len", "size(s)")
    yield "string_length_forwarded", batch + "size(s str) uint: s.len\n" + relay + named, False
    yield "string_length_with_byte_read", batch + "size(s str) uint: s.len+s[0] as uint\n" + relay + named, True
    addressed = probe.replace(" save(b,s)", " _=look(&s)\n save(b,s)")
    yield "string_length_addressed", batch + "look(s const *str) uint: (*s).len\n" + helper + addressed, True


def pointer_field_copies():
    types = """import std/vec
struct Row: name str, n uint
struct Table: rows Vec<Row>, tag str
struct Host: table *Table
"""
    read = "read(t *Table,r Row) uint uses alloc:\n t.rows.clear()\n r.n\n"
    caller = """f(t *Table) uint uses alloc:
 host=Host{t}
 h=&host
 r=t.rows[0]
"""
    yield "copy_pointer_field", types + read + caller + " read(h.table,r)\n", False
    yield "copy_pointer_named", types + read + caller + " read(r=r,t=h.table)\n", False
    receiver = """Host.go(t *Table) uint uses alloc:
 self.table=t
 r=t.rows[0]
 read(self.table,r)
"""
    yield "copy_pointer_receiver", types + read + receiver, True
    local = caller.replace(" h=&host", " self=&host")
    yield "copy_pointer_local_self", types + read + local + " read(self.table,r)\n", False
    backing = read.replace(" r.n", " r.n+(r.name[0] as uint)")
    yield "copy_pointer_backing", types + backing + caller + " read(h.table,r)\n", True
    retained = read.replace("t.rows.clear()", "t.tag=r.name")
    yield "copy_pointer_retained", types + retained + caller + " read(h.table,r)\n", True
    nested = "pick(h *Host) *Host uses alloc:\n h.table.rows.clear()\n h\n"
    yield "copy_pointer_nested", types + read + nested + caller + " read(pick(h).table,r)\n", (2, ("E130", 21))
    both = read.replace("r Row)", "r Row,s *Table)").replace(" r.n", " s.rows.clear()\n r.n")
    yield "copy_pointer_same", types + both + caller + " read(h.table,r,h.table)\n", True
    output = read.replace("r Row)", "r Row,q *uint)").replace(" r.n", " *q=r.n\n r.n")
    yield "copy_pointer_with_output", types + output + caller + " x uint=0\n read(h.table,r,&x)\n", True
