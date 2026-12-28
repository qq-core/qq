"""Check calls that modify distinct fields of one record."""


def mutable_sibling_fields():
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
