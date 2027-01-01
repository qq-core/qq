"""Follow addresses of copied records through scalar readers."""


def record_readers():
    stamp = """const K=3
struct View: data str,n uint
stamp(dst bytes,v View,k uint=K) uint:
 dst[0]=65
 v.n+k
f(dst bytes) uint:
 r=View{dst[..] as str,7}
"""
    for name, args, conflict in (
        ("named", "k=K,v=r,dst=dst", False),
        ("layout", "dst,r,View.size", False),
        ("omitted", "dst,r", True),
        ("runtime", "dst,r,r.data.len", True),
    ):
        yield "record_constant_" + name, stamp + f" stamp({args})\n", conflict
    call = " stamp(dst,r,K)\n"
    yield "record_constant_backing", stamp.replace("v.n+k", "v.n+k+v.data.len") + call, True
    value = stamp.replace("const K=3", "import std/math").replace("uint=K", "f64").replace("v.n+k", "v.n+(k as uint)")
    yield "record_constant_module", value + " stamp(dst,r,math.PI)\n", False
    get = "get(dst bytes) uint { dst[0]=1; 2 }\n"
    yield "record_constant_receiver", get + stamp + " stamp(dst,r,get(dst).size)\n", True

    walker = """import std/vec
struct Item: n uint
struct Row: name str,part Item,link const *Item
struct Table: rows Vec<Row>,total uint
Table.take(n uint) bool {total+=n;true}
Table.count(p const *Row) uint: p.part.n
visit<T>(t *T,e Row) bool:
 for i..t.count(&e): if !t.take(e.part.n+i): return false
 true
f(t *Table) bool:
 e=t.rows[0]
 visit(t,e)
"""
    yield "record_reader_loop", walker, False
    for name, body in (
        ("pointer_field", "p.link.n"),
        ("branch", "if p.part.n==0: 0 else: p.name[0] as uint"),
        ("address", "\n saved=&p.part.n\n *saved"),
        ("forward", "self.count(p)"),
    ):
        yield "reader_" + name, walker.replace("uint: p.part.n", "uint: " + body), True

    head = """import std/par
struct Reading: level int
struct Boxed<T>: value T
struct Pair:
 current par.Shared<Reading>
 other Boxed<par.Shared<Reading>>
combine(p const *Reading, q *Boxed<par.Shared<Reading>>) int: p.level+q.value.as_ref().level
read(row Pair) int uses alloc sync:
"""
    saved = " view=row.current.as_ref()\n combine(view,&row.other)\n"
    inline = " combine(q=&row.other,p=row.current.as_ref())\n"
    yield "shared_saved", head + saved, True
    yield "shared_inline_named", head + inline, True
    both = " dst=&row.other\n view=row.current.as_ref()\n combine(view,dst)\n"
    yield "shared_saved_pair", head + both, True
    pair = head.replace("read(row Pair)", "read(row,peer Pair)")
    yield "shared_different", pair + both.replace("&row.", "&peer."), False
    yield "shared_const", head.replace("q *", "q const *") + saved, False
    scalar = head.replace("Boxed<par.Shared<Reading>>", "Boxed<Reading>").replace("value.as_ref()", "value")
    yield "shared_scalar", scalar + inline, False
    indexed = head.replace("struct Pair:", "struct Item: sample par.Shared<Reading>, own Reading\nstruct Pair:")
    indexed = indexed.replace(" current par.Shared<Reading>", " current Item[2]")
    tail = " result=combine(view,&row.other)\n _=row.current[1].sample.as_ref().level\n result\n"
    for label, read, want in [
        ("handle", "row.current[0].sample.as_ref()", [("E132", 11, 9)]),
        ("inline", "&row.current[0].own", []),
    ]:
        sample = indexed + f" view={read}\n"
        yield "shared_indexed_" + label, sample + tail, want
        helper = "forward(x const *Reading) const *Reading: x\n"
        relayed = tail.replace("combine(view,", "combine(forward(view),")
        yield "shared_forwarded_" + label, sample + relayed + helper, want

    borrowed = """struct View: data str,n uint
struct Reader: n uint
Reader.read(p,q const *View) uint: p.n+(q.data[0] as uint)
count(p const *View) uint: p.n
stamp(dst bytes,v,w View) uint:
 dst[0]=65
 c=Reader{}
 """
    caller = """
f(dst bytes,s str) uint:
 r=View{dst[..] as str,7}
 safe=View{s,8}
 stamp(dst,r,safe)
"""
    for name, body, conflict in (
        ("named", "c.read(q=&w,p=&v)", False),
        ("mixed", "c.read(&v,&w)+count(&v)", False),
        ("swapped", "c.read(q=&v,p=&w)", True),
        ("repeated", "c.read(&v,&v)", True),
        ("later", "c.read(&v,&w)+(v.data[0] as uint)", True),
    ):
        yield "borrowed_record_" + name, borrowed + body + caller, conflict
    mutable = borrowed.replace("p,q const *View", "p,q *View")
    yield "borrowed_record_mutable", mutable + "c.read(&v,&w)" + caller, True
