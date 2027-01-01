"""Follow addresses of copied records through scalar readers."""


def record_readers():
    yield from captured_fields()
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


def captured_fields():
    order = """import std/vec
struct Pair: order,keys Vec<uint>
sort(p *Pair) uses alloc:
"""
    compare = " p.order.sort_by(|i,j const *uint| if *p.{}.ref(*i)<*p.{}.ref(*j): -1 else: 1)\n"
    yield "capture_compare", order + compare.format("keys", "keys"), False
    yield "capture_compare_overlap", order + compare.format("keys", "order"), (2, ("E130", 2))

    local = order.replace("sort(p *Pair)", "sort()") + " use p=Pair{vec.new<uint>(),vec.new<uint>()}\n"
    yield "capture_local_owner", local + compare.format("keys", "keys"), False
    moved = local.replace(" use p=", " p=") + " get=|| p.keys.len\n q=p\n _=q.order.len\n _=get()\n"
    yield "capture_moved_owner", moved, [("E130", 8, 4)]

    caller = """struct Row: a,b,c uint
change(x *uint,k Fn() uint) uint:
 *x+=1
 k()
f(p *Row) uint:
"""
    for name, body, conflict in (
        ("fields", "p.b+uint(p.c)", False),
        ("condition", "if p.b!=0: p.c else: p.a", True),
        ("whole", "{ q=p; p.b+q.a }", True),
        ("nested", "{ g=|| p.a; p.b+g() }", True),
        ("deferred", "{ defer { _=p.a }; p.b }", True),
    ):
        yield "capture_" + name, caller + f" change(&p.a,|| {body})\n", conflict
    pair = caller.replace("f(p *Row)", "f(p,q *Row)")
    for field, conflict in (("p.a", False), ("p.b", True), ("q.c", True)):
        yield "capture_pair_" + field.replace(".", "_"), pair + f" change(&{field},|| q.c+p.b)\n", conflict
    refs = caller.replace("a,b,c uint", "a,b *uint")
    yield "capture_shared_storage", refs + " change(p.a,|| *p.b)\n", True
    saved = order.replace("sort(p *Pair)", "read(p *Pair) uint") + " get=|| *p.keys.ref(0)\n"
    for field, sites in (("order", False), ("keys", [("E130", 6, 2)])):
        yield "capture_saved_" + field, saved + f" p.{field}.push(1)\n get()\n", sites

    joined = caller.replace("f(p *Row)", "f(p *Row,t bool)") + " read=|| p.b\n"
    for field, conflict in (("c", False), ("a", True)):
        yield "capture_join_" + field, joined + f" if t: read=|| p.{field}\n change(&p.a,read)\n", conflict
    # Replacing the binding invalidates all field loans, even on just one path.
    rebind = joined.replace("f(p *Row", "f(p,q *Row") + " if t: p=q\n"
    record = joined.replace("f(p *Row,t bool) uint:", "f(t bool) uint:\n p=Row{1,2,3}")
    local = record + " if t: p=Row{4,5,6}\n"
    for name, src, line in (("pointer", rebind, 8), ("record", local, 9)):
        yield "capture_rebind_" + name, src + " change(&p.a,read)\n", [("E130", line, 14)]
        yield "capture_rebind_overlap_" + name, src + " change(&p.b,read)\n", (2, ("E130", 14))
    yield "capture_update_sibling", record + " if t: p.a=5\n change(&p.a,read)\n", False
    yield "capture_reload", joined + " saved=read\n if t: p.b=5\n saved()\n", False
    for name, update in (
        ("address", "x=&p.b\n if t: x=&p.c\n *x=4"),
        ("pointer", "q=p\n q.b++"),
        ("callback", "set=|| { p.b=4 }\n set()"),
    ):
        yield "capture_reload_" + name, joined + f" {update}\n read()\n", False
    method = joined.replace("change(", "Row.set(): b=4\nchange(")
    yield "capture_receiver_reload", method + " p.set()\n read()\n", False
    yield "capture_returned_receiver", method + " row=|| p\n row().set()\n read()\n", False
    yield "capture_saved_address", joined + " x=&p.b\n p.b=5\n read()+*x\n", [("E130", 9, 10)]
    yield "capture_text_backing", """struct Row: a byte[4],b str
change(x *byte,k Fn() byte) byte:
 *x=1
 k()
f(p *Row) byte:
 change(&p.a[0],|| p.b[0])
""", True
