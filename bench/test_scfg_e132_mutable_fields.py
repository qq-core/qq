"""Check calls that modify distinct fields of one record."""


def mutable_sibling_fields():
    yield from interface_arguments()
    decl = """import std/vec
struct Assembler: words vec.Vec<uint>, imports vec.Vec<str>
struct State: code Assembler, ro Buf
"""
    body = """handle(a *Assembler, ro *Buf, n uint) uint uses alloc:
 a.words.push(n)
 ro.push("x")
 a.words.len
"""
    caller = """probe(g *State) uint uses alloc:
 handle(&g.code, &g.ro, 3)
"""
    yield "mutable_sibling_unused", decl + body + caller, False
    yield "mutable_sibling_named", decl + body + caller.replace(
        "handle(&g.code, &g.ro, 3)", "handle(ro=&g.ro,n=3,a=&g.code)"), False
    used = body.replace(" a.words.len", " a.words.len+(a.imports[0][0] as uint)")
    yield "mutable_sibling_read", decl + used + caller, True
    whole = body.replace(" a.words.push(n)", " bump(a,n)")
    forwarded = "bump(a *Assembler,n uint) uses alloc: a.words.push(n)\n"
    yield "mutable_sibling_whole", decl + forwarded + whole + caller, True
    indirect = decl.replace("struct State: code Assembler", "struct Part: code Assembler\nstruct State: part *Part")
    yield "mutable_sibling_indirect", indirect + body + caller.replace("&g.code", "&g.part.code"), True
    yield "mutable_sibling_indexed_row", """import std/vec
struct Part: words vec.Vec<uint>, extra ?*uint
struct State: code Part, rows vec.Vec<str>
handle(a *Part,out *str,n uint) uint uses alloc:
 a.words.push(n)
 *out="literal"
 a.words.len
probe(g *State) uint uses alloc:
 handle(&g.code,&g.rows[0],3)
""", True
    yield "mutable_sibling_retained_backing", """struct Part: n uint, view str
struct State: left Part, right Buf
handle(left *Part,right *Buf) uses alloc:
 left.n+=1
 right.push("x")
probe(s *State) uses alloc:
 s.left.view=s.right.as_str()
 handle(&s.left,&s.right)
""", True
    yield from increment_fields()
    yield from field_addresses()
    yield from interface_literals()
    yield from interface_element_addresses()
    yield from interface_tables()


def interface_tables():
    decl = """iface Step: bump()
struct Cell: n uint
Cell.bump(): n++
struct Box: step Step
pair(x,y Step):
 x.bump()
 y.bump()
observe(x Step,y const *Cell):
 x.bump()
 _=y.n
f(a,b Cell,i uint):
"""
    table = decl + " t Step[2]=[&b,&a]\n"
    for label, index, conflict in (("same", "0", True), ("other", "1", False), ("unknown", "i", True)):
        yield "interface_table_" + label, table + f" pair(t[0],t[{index}])\n", conflict
        boxes = decl + " t=[Box{&b},Box{&a}]\n x=t[0].step\n"
        copy = boxes + f" _=[x,t[{index}].step]\n"
        yield "interface_table_field_" + label, copy, (4,) if conflict else False
    for name, target, conflict in (("same", "b", True), ("other", "a", False)):
        yield "interface_table_read_" + name, table + f" s=t\n observe(s[0],&{target})\n", conflict
    changed = table + " p=&t[0]\n *p=&a\n pair(t[0],t[1])\n"
    yield "interface_table_update", changed, True
    view = table + " v=t[..]\n v[0]=&a\n pair(t[0],t[1])\n"
    line = len(view.splitlines())
    yield "interface_table_view", view, [("E122", line - 1, 2), ("E132", line, 2)]
    reversed_table = table + " s Step[2]=[&a,&b]\n"
    yield "interface_table_shared", reversed_table + " pair(t[0],s[1])\n", True
    yield "interface_table_distinct", reversed_table + " pair(t[0],s[0])\n", False


def interface_element_addresses():
    decl = """iface Step: bump()
struct Cell: n uint
Cell.bump(): n++
struct Row: a,b Cell
observe(x Step,y const *Cell):
 x.bump()
 _=y.n
f(i uint):
 r Row[2]
"""
    for case, right, conflict in (
        ("same", "&r[0].a", True), ("index", "&r[i].a", True),
        ("row", "&r[1].a", False), ("field", "&r[0].b", False),
    ):
        call = f" observe(&r[0].a as Step,{right})\n"
        yield "interface_element_" + case, decl + call, conflict
        copy = f" x Step=&r[0].a\n y=x\n _=[y,{right} as Step]\n"
        yield "interface_copy_" + case, decl + copy, (4,) if conflict else False
    update = " x Step=&r[1].a\n if i==0: x=&r[0].a\n observe(x,&r[0].a)\n"
    yield "interface_reassigned", decl + update, True


def interface_literals():
    decl = """iface Step: bump()
struct Cell: n uint
Cell.bump(): n++
struct Item: step Step,read const *Cell
"""
    for name, value, conflict in (("copy", "a", True), ("other", "b", False)):
        alias = f"f(a,b Step):\n p={value}\n _=[a,p]\n"
        yield "interface_array_" + name, decl + alias, (4,) if conflict else False
        item = f"f(a,b Cell):\n _=Item{{read=&a,step=&{value} as Step}}\n"
        yield "interface_item_" + name, decl + item, (4,) if conflict else False
        nested = f"f(a,b,c Cell):\n _=[Item{{&a,&c}},Item{{&{value},&c}}]\n"
        yield "interface_nested_" + name, decl + nested, (4,) if conflict else False


def increment_fields():
    decl = """import std/vec
struct Assembler: pos uint, imports vec.Vec<str>
struct State: code Assembler, ro Buf
"""
    body = """handle(a *Assembler, ro *Buf) uses alloc:
 a.pos++
 ro.push("x")
"""
    caller = """probe(g *State) uses alloc:
 handle(&g.code,&g.ro)
"""
    yield "mutable_sibling_increment", decl + body + caller, False
    yield "mutable_sibling_decrement", decl + body.replace("++", "--") + caller, False
    indexed = body.replace(' a.pos++\n ro.push("x")', ' ro.push("x")\n a.pos[a.imports[0][0] as uint]++')
    linked = caller.replace(" handle(", " g.code.imports.push(g.ro.as_str())\n handle(")
    yield "mutable_sibling_increment_shared_index", decl.replace("pos uint", "pos uint[256]") + indexed + linked, True
    yield "mutable_sibling_increment_parent", decl + """handle(a *Assembler,out *uint):
 a.pos++
 *out+=1
probe(g *State):
 handle(&g.code,&g.code.pos)
""", True


def field_addresses():
    head = """struct Pair: x,y uint
copy(dst *uint,src const *uint): *dst=*src
"""
    local = head + "probe():\n r=Pair{}\n"
    array = head + "struct Cells: items Pair[2]\nprobe():\n r=Cells{}\n"
    saved = array + " q=&r.items[1]\n"
    for name, prefix, base, ptr in (
        ("record", local, "r", "&r"),
        ("element", array, "r.items[1]", "&r.items[1]"),
        ("saved", saved, "r.items[1]", "q"),
    ):
        loop = prefix + ' for f in Pair.fields:\n  if f.name=="x":'
        for field in "xy":
            same = field == "x"
            other = f"&{base}.{field}"
            yield f"reflect_{name}_{field}", loop + f" copy(f.ptr({ptr}),{other})\n", (19,) if same else False
            yield f"address_{name}_{field}", prefix + f" copy({other},&({ptr}).x)\n", same

    yield "address_deref", local + " copy(&(*(&r)).x,&r.y)\n", False
    yield "address_rebind", saved + " q=&r.items[0]\n copy(&q.x,&r.items[0].x)\n", True
    yield "address_indirect", head + """struct Holder: left,right *Pair
probe(r Holder):
 copy(&(&r).left.x,&r.right.x)
""", True

    fields = head + "struct Holder: left,right Pair[2]\nprobe(r Holder):\n"
    for side in ("left", "right"):
        yield f"address_arrays_{side}", fields + f" copy(&(*(&r)).left[0].x,&r.{side}[0].x)\n", side == "left"


def interface_arguments():
    decl = """iface Step: bump()
struct Cell: n uint
Cell.bump(): n++
struct Holder: step Step
pair(x,y Step): _=x
observe(step Step,read const *Cell): _=read.n
"""
    for name, value, conflict in (("same", "a", True), ("other", "b", False)):
        copy = f"f(a,b Step):\n p={value}\n pair(a,p)\n"
        yield "interface_pair_" + name, decl + copy, conflict
        named = f"f(a,b Cell):\n observe(read=&a,step=&{value})\n"
        yield "interface_named_" + name, decl + named, conflict
        field = f"f(a,b Cell):\n h=Holder{{&{value}}}\n observe(h.step,&a)\n"
        yield "interface_field_" + name, decl + field, conflict
