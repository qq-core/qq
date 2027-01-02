"""Paired E132 controls for the argument checks in test_scfg_e132_fields."""


def slice_contracts():
    if __package__:
        from .cases import slices, splits
    else:
        from cases import slices, splits
    matrix = {c.name: c.code for c in (*slices.CASES, *splits.CASES)}
    for name, conflict in (
        ("indirect", True), ("retained", (4,)), ("dynamic_three", False),
        ("correlated_branch_join", False), ("correlated_branch_reslice", True),
    ):
        yield "split_" + name, matrix["slice_" + name], conflict
    pair = matrix["slice_correlated_branch_join"]
    for name, expr in (("left", "l[..],r"), ("right", "l,r[1..]"), ("cast", "l,r as const []uint")):
        yield "split_" + name, pair.replace("mix(l,r)", f"mix({expr})"), True
    yield "split_known", pair.replace(" if c { l=b[..m]; r=b[m..] }\n", "").replace("mix(l,r)", "mix(l,r[..])"), False
    array = """struct Pair: x,y bytes
next() uint: 0
write(x,y bytes,n uint): x[0]=y[n]
run(m uint):
 a byte[4]
"""
    yield "split_static", array + " write(a[..2],a[2..],next())\n", False
    yield "split_dynamic", array + " write(a[..m],a[m..],next())\n", False
    yield "split_record", array + " _=Pair{a[..2],a[2..]}\n", (4,)
    yield "split_array", array + " _=[a[..2],a[2..]]\n", (4,)
    method = """struct M: n uint
M.put(x,y bytes,i uint): x[i]=y[0]
M.touch(x,y bytes) { trust { n++ }; x[0]=y[0] }
next() uint: 0
run():
 a byte[4]
 m=M{}
"""
    yield "split_method", method + " m.put(a[..2],a[2..],0)\n", False
    yield "split_method_call", method + " m.put(a[..2],a[2..],next())\n", False
    yield "split_method_overlap", method + " m.put(a[..3],a[2..],next())\n", True
    yield "split_method_trust", method + " m.touch(a[..2],a[2..])\n", True


def byte_windows():
    if __package__:
        from .test_scfg_e132_views import byte_reads
    else:
        from test_scfg_e132_views import byte_reads
    yield from byte_reads()
    yield from slice_contracts()
    imports = """import std/str
import std/bytes
"""
    local = imports + "f(s str):\n dst byte[16]\n"
    named = " _=bytes.copy_slice(src=s[..],dst=dst[..])\n"
    yield "named_copy", local + named + " bytes.copy_slice(src=s[1..],dst=dst[1..])\n", False
    yield "named_alias", local + named + " bytes.copy_slice(src=dst[..],dst=dst[1..])\n", (2, ("E122", 2))
    tail = " bytes.copy_slice(dst[1..],s[1..])\n"
    yield "mem_copy", local.replace("):", ") uses mem:") + named + tail, True
    yield "loop_copy", local + " for i..2:\n " + tail, False
    yield "packed_buffer", imports + """struct Packed: dst *str.Buf,src str
bridge(x Packed): fill(x.dst,x.src)
g(a *str.Buf):
 x=Packed{a ""}
 x.src=a.as_str()
 bridge(x)
fill(dst *str.Buf,s str):
 _=bytes.copy_slice(dst[..],s[..])
 bytes.copy_slice(dst[1..],s[..])
""", True

    if __package__:
        from .cases.slices import CASES
    else:
        from cases.slices import CASES
    slices = {c.name: c.code for c in CASES}
    for name in ("stored_choice", "stored_rebind", "string_slot"):
        yield name, slices["slice_" + name], name == "stored_choice"
    table = slices["slice_stored_choice"].split("run(")[0] + "run(s,t,u []str,x,y bytes,b bool):\n "
    for name, store, read, conflict in (
        ("alias", "v=s\n remember(s,x)", "v[0]", True),
        ("prior", "remember(s,y)\n remember(s,x)", "s[0]", True),
        ("earlier", "s[0]=y as str\n remember(if b: s else: t,x)", "s[0]", True),
        ("distinct", "remember(if b: s else: t,x)", "u[0]", False),
        ("saved", "v=s\n s=t\n remember(s,x)", "v[0]", False),
    ):
        yield "stored_" + name, table + store + f"\n write(x,{read})\n", conflict

    fixed = imports + """f(s str):
 a byte[8]
 mid=s[1..]
 part=mid[1..]
 _=bytes.copy_slice(a[..],s)
"""
    yield "fixed_copy", fixed + " bytes.copy_slice(a[1..],part)\n", False
    yield "fixed_const", fixed.replace("s str", "s const []byte") + " bytes.copy_slice(a[1..],s[1..])\n", False
    yield "fixed_rebound", fixed + " part=a[..] as str\n bytes.copy_slice(a[1..],part)\n", (2, ("E122", 2))
    yield "fixed_addr", imports + """set(p *str,t str): *p=t
f(s str):
 a byte[8]
 part=s[..]
 _=bytes.copy_slice(a[..],s)
 set(&part,a[..] as str)
 bytes.copy_slice(a[1..],part)
""", (2, ("E122", 2))
    yield "nested_copy", fixed + " bytes.copy_slice(a[1..],s[1..][1..])\n", False
    yield "nested_alias", fixed + " bytes.copy_slice(a[1..],a[1..][1..])\n", (2, ("E122", 2))
    typed = fixed.replace("part=", "part str=")
    yield "fixed_typed", typed + " bytes.copy_slice(a[1..],part)\n", False
    full = typed.replace("mid[1..]", "s")
    yield "fixed_named", full + " bytes.copy_slice(a[1..],part)\n", False
    yield "named_rebound", full + " part=a[..] as str\n bytes.copy_slice(a[1..],part)\n", (2, ("E122", 2))
    # Generic calls can lower to different numbers of operations in the two compilers.
    before = "map<T>(x T) T: x\nf(s str):\n dst byte[16]\n" + " _=(map<byte>)(1)\n" * 180
    yield "copy_after_calls", imports + before + named + tail, False
    alias = typed.replace("mid[1..]", "a[..] as str")
    yield "typed_alias", alias + " bytes.copy_slice(a[1..],part)\n", (2, ("E122", 2), ("E130", 26))
    bounds = imports + """idx(a bytes) uint { a[0]=1; 0 }
f(s str):
 a byte[8]
 _=bytes.copy_slice(a[..],s)
 bytes.copy_slice(a[..],s[idx(a[..])..])
"""
    yield "bound_write", bounds, True
    deep = "idx(a[..])" + "+0" * 18
    yield "deep_bound_write", bounds.replace("idx(a[..])", deep), True
    # Report the destination slice itself at every index depth.
    for depth in (0, 18):
        index = "idx(a[..])" + "+0" * depth
        dest = bounds.replace("a[..],s[idx(a[..])..]", f"a[{index}..],s")
        yield f"dest_bound_write_{depth}", dest, (19,)
    upper = bounds.replace("s[idx(a[..])..]", "s[..s.len][1..]")
    yield "upper_read", upper, False
    yield "upper_write", upper.replace("s[..s.len]", f"s[..{deep}]"), True
    copier = imports + """peek(dst bytes,src const []byte) uint:
 n=dst.len
 n min=src.len
 trust { if n>0&&dst.ptr!=src.ptr: memcpy(dst.ptr,src.ptr,n) }
 n
f(s str):
 a byte[16]
 _=bytes.copy_slice(a[..],s)
 peek(a[..],s)
"""
    yield "copy_body", copier, False
    yield "reverse_lengths", copier.replace("dst.len", "src.len").replace("min=src.len", "min=dst.len"), False
    yield "large_count", copier.replace("min=", "max="), True
    yield "changed_count", copier.replace("src.ptr,n)", "src.ptr,n+1)"), True
    yield "raw_out", copier.replace("n=dst.len", "n=trust { (*(dst.ptr as *str)).len }"), True
    generic = copier.split("f(s str):")[0].replace("peek(", "peek<T>(").replace("[]byte", "[]T")
    generic += "f(s str):\n dst byte[16]\n _=(peek<byte>)(dst[..],s[..])\n"
    yield "generic_copy", generic + " (peek<byte>)(dst[1..],s[1..])\n", False
    yield "generic_overlap", generic + " (peek<byte>)(dst[1..],dst[..])\n", (2, ("E122", 2))


def reservations():
    if __package__:
        from .test_scfg_e132_reservations import argument_evaluations, scalar_stores
    else:
        from test_scfg_e132_reservations import argument_evaluations, scalar_stores
    yield from argument_evaluations()

    record = """struct Row: n uint
struct Pair: a,b Row
store(dst *Row,src const *Row): dst.n=src.n
"""
    for name, setup, args, conflict in (
        ("saved", "f(p Row):\n q=&p", "q,&p", True),
        ("copied", "f(p *Row):\n q=p", "q,p", True),
        ("field", "f(p Pair):\n q=&p", "&q.a,&p.a", True),
        ("sibling", "f(p Pair):\n q=&p", "&q.a,&p.b", False),
    ):
        yield "scalar_slot_" + name, f"{record}{setup}\n store({args})\n", conflict

    yield "returned_slot", record + """get(p *Pair) *Row: &p.a
f(p Pair):
 store(get(&p),&p.a)
""", True
    yield "returned_member", record + """struct Hold: ptr *Row
get(h *Hold) *Row: h.ptr
f(p Pair):
 h=Hold{&p.a}
 q=get(&h)
 store(q,&p.a)
""", True
    shared = """struct Row: n uint,backing const *uint
store(dst *Row,src const *Row): dst.n=src.n
identity(x *Row) *Row: x
f(x const *uint):
 a=Row{1,x}
 b=Row{2,x}
"""
    for name, args, conflict in (
        ("direct", "&a,&b", False),
        ("returned", "identity(&a),&b", False),
        ("same", "identity(&a),&a", True),
    ):
        yield "shared_backing_" + name, shared + f" store({args})\n", conflict
    indexed = record + """id(x *Row) *Row: x
choose(x,y *Row) *Row: y
"""
    for kind, ty in (("slice", "[]Row"), ("array", "Row[2]")):
        for name, init, ptr, conflict in (
            ("saved", "q=&s[0]", "q", False),
            ("same", "q=&s[1]", "q", True),
            ("copied", "q=&s[0]\n r=id(q)", "r", False),
            ("copied_same", "q=&s[1]\n r=q", "r", True),
            ("rebind", "q=&s[0]\n q=&s[1]", "q", True),
            ("returned", "i=0", "id(&s[0])", False),
            ("returned_same", "i=0", "id(&s[1])", True),
            ("other", "i=0", "choose(&s[0],&s[1])", True),
        ):
            src = indexed + f"f(s {ty}):\n {init}\n store({ptr},&s[1])\n"
            yield f"scalar_{kind}_{name}", src, conflict
    for name, init, expected in (
        ("two", "q=&s[0]\n r=&s[1]", False),
        ("alias", "q=&s[0]\n r=q", True),
        ("rebase", "q=&s[1]\n s=s[1..]\n r=&s[0]", (2, ("E130", 8))),
        ("branch", "q=&s[0]\n r=&s[1]\n if b: r=q", True),
    ):
        yield "saved_" + name, indexed + f"f(s []Row,b bool):\n {init}\n store(q,r)\n", expected
    yield "effect_bound", record + """_id(x *Row) *Row uses mem: x
f(s []Row) uses mem:
 store(_id(&s[0]),&s[1])
""", True
    decl = """bump(p *uint) uint { *p+=1; *p }
take(p *uint,n uint): *p+=n
"""
    for name, header, call, conflict in (
        ("local", "f():\n x=1", "take(&x,bump(&x))", False),
        ("param", "f(p *uint):", "take(p,bump(p))", False),
        ("named", "f(p *uint):", "take(p=p,n=bump(p))", False),
        ("reverse", "f(p *uint):", "take(n=bump(p),p=p)", True),
        ("saved", "f():\n x=1\n p=&x", "take(p,bump(p))", True),
        ("rebound", "f(p *uint):\n x=1\n p=&x", "take(p,bump(p))", True),
        ("addressed", "f(p *uint):\n q=&p", "take(p,bump(p))", True),
        ("conditional", "f(p,q *uint,b bool):\n if b: p=q", "take(p,bump(p))", True),
        ("projected", "struct R: x uint\nf(r *R):", "take(&r.x,bump(&r.x))", True),
        ("wrapped", "f(p *uint):", "take(p,1+bump(p))", True),
        ("callback", "f(p *uint,g fn(*uint) uint):", "take(p,g(p))", True),
        ("indirect", "f(p *uint,g fn(*uint,uint)):", "g(p,bump(p))", True),
    ):
        yield "reserve_" + name, f"{decl}{header}\n {call}\n", conflict
    yield "reserve_dispatch", decl + """pair(p *uint,n uint,q *uint): *p=*q+n
f(p *uint):
 pair(p,bump(p),p)
""", True
    yield from scalar_stores()
    yield "reserve_retained", """get(p *uint) *uint { *p+=1; p }
take(p,q *uint): *p=*q
f(p *uint):
 take(p,get(p))
""", True


def receiver_retention():
    if __package__:
        from .test_scfg_e132_stores import record_stores
    else:
        from test_scfg_e132_stores import record_stores
    yield from record_stores()

    # Both a precise field loan and a whole-record loan reach the same input.
    seed = """import std/vec
struct Decl: name str, n uint, flag byte
struct Scope: name str, names Vec<str>, n uint
struct Walk: scope *Scope
Scope.add(s str) uses alloc: names.push(s)
Scope.seed(d Decl) uses alloc:
 name=d.name
 add(d.name)
clear(w *Walk) uses alloc: w.scope.names.clear()
walk(w *Walk,d const *Decl): w.scope.n=d.n
f(w *Walk,d Decl) uses alloc:
 w.scope.seed(d)
 clear(w)
 walk(w,&d)
"""
    yield "receiver_field_input", seed, False
    addr = seed.replace("names Vec<str>", "names Vec<str>, dst *uint").replace("w.scope.n=d.n", "*w.scope.dst=d.n")
    prior = addr.replace(" clear(w)", " w.scope.dst=&d.n")
    yield "receiver_field_prior_address", prior, [("E122", 13, 2), ("E130", 14, 10), ("E132", 14, 2)]
    ptr = addr.replace("flag byte", "flag byte, dst *uint").replace(" add(d.name)", " add(d.name)\n dst=d.dst")
    yield "receiver_field_input_pointer", ptr.replace("*w.scope.dst=d.n", "*w.scope.dst=*d.dst"), True
    projected = """struct Src: data byte[2]
struct Scope: text str
Scope.copy(y []byte): y[0]=text[0]
f(s *Scope,x,z *Src):
 s.text=x.data[..] as str
"""
    for src in ("x", "z"):
        yield "receiver_field_bytes_" + src, projected + f" s.copy({src}.data[..])\n", src == "x"
    for name, ty, bind, store, arg in (
        ("text", "str", "x[..] as str", "y[0]=scope.v[0]", "[]byte"),
        ("slice", "[]uint", "x", "scope.v[0]=y[0]", "const []uint"),
    ):
        code = f"""struct Scope: v {ty}
struct Walk: scope *Scope
Walk.copy(y {arg}): {store}
copy(w *Walk,y {arg}): {store.replace("scope.", "w.scope.")}
f(w *Walk,x,y {arg.removeprefix("const ")}):
 w.scope.v={bind}
"""
        for label, call in (("method", "w.copy("), ("function", "copy(w,")):
            for root in ("x", "y"):
                yield f"receiver_field_{name}_{label}_{root}", code + f" {call}{root})\n", root == "x"

    for name, ty, lhs, rhs, arg in (
        ("pointer", "*uint", "*dst", "*src", "*uint"),
        ("slice", "[]uint", "dst[0]", "src[0]", "[]uint"),
        ("record", "*Row", "dst.n", "*src", "*uint"),
    ):
        decl = f"""struct Row: n uint
struct Holder: dst {ty}
Holder.keep(x {ty}): dst=x
Holder.copy(src const {arg}): {lhs}={rhs}
copy(h *Holder,src const {arg}): {lhs.replace("dst", "h.dst")}={rhs}
f(h *Holder,x,y {ty}):
"""
        for how, assign in (("direct", "h.dst=x"), ("setter", "h.keep(x)")):
            for root in ("x", "y"):
                value = f"&{root}.n" if name == "record" else root
                for mode, call in (("method", f"h.copy({value})"), ("function", f"copy(h,{value})")):
                    source = decl + f" {assign}\n {call}\n"
                    yield f"receiver_field_{name}_{how}_{root}_{mode}", source, root == "x"

    direct = """struct Cell: dst *uint,n uint
Cell.read(src const *uint): n=*src
read(h *Cell,src const *uint): h.n=*src
f(h *Cell,x *uint):
 h.dst=x
"""
    for name, call in (("method", "h.read(x)"), ("function", "read(h,x)")):
        yield f"receiver_field_inline_{name}", direct + " " + call + "\n", False
    inside = direct.replace("f(h *Cell,x *uint):\n h.dst=x", "Cell.run(x *uint):\n dst=x\n read(x)")
    yield "receiver_field_inline_implicit", inside, False
    nested = """struct Cell: dst *uint,label str
struct Box: a,b Cell
struct Outer: box Box
Cell.copy(src const *uint): *dst=*src
Outer.label(s str): *box.a.dst=s.len
copy(h *Cell,src const *uint): *h.dst=*src
f(h *Outer,x,y *uint,s str):
 h.box.a.dst=x
 h.box.b.dst=y
"""
    for label, head in (("method", "h.box.a.copy("), ("function", "copy(&h.box.a,")):
        for root in ("x", "y"):
            yield f"receiver_field_nested_{label}_{root}", nested + f" {head}{root})\n", root == "x"
    yield "receiver_field_text", nested + " h.box.a.label=s\n h.label(s)\n", False
    for label, method in (("implicit", ""), ("explicit", "self.")):
        for root in ("x", "y"):
            for op, call in (("direct", f"copy({root})"), ("nested", f"set(bump({root}))")):
                src = f"""struct H: dst *uint
bump(x *uint) uint {{*x+=1;*x}}
H.set(v uint): *dst=v
H.copy(v const *uint): *dst=*v
H.run(x,y *uint):
 dst=x
 {method}{call}
"""
                yield f"receiver_field_{op}_{label}_{root}", src, root == "x"
    pair = """struct Pair: left,right uint[2]
Pair.put(data const []uint): left[0]=data[0]
struct Box: pair Pair
"""
    for name, obj, path, field, conflict in (
        ("read", "*Box", "box.pair", "right", False),
        ("same", "*Box", "box.pair", "left", True),
        ("copy", "Box", "box.pair", "right", False),
        ("twice", "*Outer", "box.inner.pair", "right", False),
        ("twice_same", "*Outer", "box.inner.pair", "left", True),
    ):
        source = pair + f"struct Outer: inner Box\nf(box {obj}):\n {path}.put({path}.{field}[..])\n"
        yield "inline_pair_" + name, source, conflict
    ptr = pair.replace("pair Pair", "pair *Pair") + "f(box *Box):\n box.pair.put(box.pair.right[..])\n"
    yield "inline_pair_pointer", ptr, True
    nested = pair + "struct P: inside *Box\nf(p *P):\n p.inside.pair.put(p.inside.pair.right[..])\n"
    yield "inline_pair_loaded", nested, True
    yield "inline_pair_implicit", pair + "Box.f(): pair.put(self.pair.right[..])\n", False
    for name, result, tail in (("store", "", "saved=data"), ("return", " const []uint", "data")):
        decl = f"""struct P: a,b uint[2],saved const []uint
P.take(data const []uint){result}:
 a[0]=data[0]
 {tail}
"""
        yield "implicit_" + name, decl + "P.copy():\n take(b[..])\n", True
        yield "explicit_" + name, decl + "f(p *P):\n p.take(p.b[..])\n", True
    frame = """struct Frame: pixels byte[8]
Frame.present(src []byte): pixels[0]=src[0]
Frame.read() []byte: pixels[..]
f(win,other *Frame):
"""
    yield "frame_same", frame + " win.present(win.read())\n", True
    yield "frame_other", frame + " win.present(other.read())\n", False


def selectors():
    record = """struct V: mode uint, text str
V.put(s str): text=s
"""
    choose = "if mode==0: a elif mode==1: b else: c"
    literals = '"a","b","c"'
    for kind, args, body, conflict in (
        ("basic", literals, choose, False),
        ("reordered", 'c="c",a="a",b="b"', choose, False),
        ("receiver", literals, choose[:-1] + "text", True),
        ("first", literals, choose.replace("0: a", "0: text"), True),
        ("middle", literals, choose.replace("1: b", "1: text"), True),
        ("retained", '"a",v.text,"c"', choose, True),
        ("change", literals, "\n mode++\n " + choose, True),
        ("defer", literals, "\n defer { mode++ }\n " + choose, True),
        ("iterator", literals, "\n if mode==3:\n  for s in [text]: return s\n " + choose, True),
    ):
        method = "V.pick(a,b,c str) str: " + body + "\n"
        yield "selector_" + kind, record + method + f"f(v *V):\n v.put(v.pick({args}))\n", conflict
    yield "selector_two", record + """V.pick(a,b str) str: if mode==0: a else: b
f(v *V):
 v.put(v.pick("a","b"))
""", False
    choice = record + """V.pick(a,b str) str: if mode==0: a else: b
bump(v *V) uint { v.mode++; 1 }
"""
    yield "selector_sibling", choice + """use2(i uint,s str) uint: i+s.len
f(v *V):
 use2(bump(v),v.pick("a","b"))
""", True
    yield "selector_sibling_method", choice + """V.use2(s str,i uint): text=s
f(v *V):
 v.use2(v.pick("a","b"),bump(v))
""", True
    yield "selector_scalar_default", choice + """V.emit(s str,b bool=false): text=s
f(v *V):
 v.emit(v.pick("a","b"))
""", False
    yield "selector_default", record + """V.pick(a str,b str="b") str: if mode==0: a else: text
f(v *V):
 v.put(v.pick("a"))
""", True
    nested = record + """struct Root: slots V[2], text str
Root.put(s str): text=s
idx(v *Root) uint { v.text="x"; 0 }
V.pick(a,b str) str: if mode==0: a else: b
f(v *Root):
"""
    for depth in (0, 18):
        ix = "idx(v)" + "+0" * depth
        yield f"selector_index_{depth}", nested + f' v.put(v.slots[{ix}].pick("a","b"))\n', (8,)
    yield "selector_operand", record + """V.pick(a,b str) str: if mode==0: a else: b
bump(v *V) str:
 v.mode++
 "changed"
f(v *V):
 v.put(v.pick("a",bump(v)))
""", (8,)


def lookup_reads():
    decl = """struct Item: tag str, n uint
struct Table: rows Item[2],pos uint
struct Scope: tab *Table, name str
Table.find(i uint,n str) bool:
 row=&rows[i]
"""
    method = """ row.tag==n
"""
    walk = """lookup(p *Scope,n str) uint:
 i=2
 while i>0:
  i--
  if p.tab.find(i,n): return i
 7
f(p *Scope):
 lookup(p,p.name)
"""
    for name, body, conflict in (
        ("read", "", False),
        ("store", " row.tag=n", True),
        ("field", " row.n++", True),
        ("self", " pos++", True),
        ("index", " rows[i].tag=n", [("E130", 7, 2), ("E132", 15, 2)]),
        ("defer", " defer { row.n++ }", True),
        ("trust", " trust { _=row.n }", True),
    ):
        yield "pointer_method_" + name, decl + (body + "\n" if body else "") + method + walk, conflict
    whole = decl + method + walk
    for name, line, conflict in (
        ("counter", "i-=1", False),
        ("direct", "p.name=n", True),
        ("indirect", "p.tab.pos++", True),
        ("cleanup", "defer { p.tab.pos++ }", True),
        ("retained", "p.tab.rows[i].tag=n", True),
    ):
        yield "lookup_loop_" + name, whole.replace("i--", line), conflict
    yield "lookup_indirect", whole.replace(" lookup(p,p.name)", " op=lookup\n op(p,p.name)"), True

    for kind, code, overlap in (("read", "i", False), ("write", "defer { pos++ }; i", True)):
        mark = "Table.mark(i uint) uint { " + code + " }\n"
        body = whole.replace("Table.find", mark + "Table.find").replace("&rows[i]", "&rows[self.mark(i)]")
        yield "address_index_" + kind, body, overlap
