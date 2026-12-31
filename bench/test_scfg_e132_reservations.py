"""Check when a scalar argument or field can be evaluated without keeping its backing live."""


def argument_evaluations():
    yield from completed_scalar()
    yield from scalar_outputs()
    yield from scalar_iterations()
    yield from indexed_owner()


def completed_scalar():
    record = """import std/vec
struct State: values Vec<uint>,next uint
read(p *State,t uint) uint: p.next+t
"""
    prefix = record + """State.step(i uint) uint:
 if i<values.len: values[i]=next
 next++
 next
bump(p *State) uint:
 p.next++
 p.next
"""
    for name, body, conflict in (
        ("cache", "read(p,p.step(0))", False),
        ("local", "t=p.step(0)\n read(p,t)", False),
        ("rebound", "p=q\n read(p,p.step(0))", True),
        ("joined", "if p.next>0: p=q\n read(p,p.step(0))", True),
        ("address", "slot=&p\n read(p,p.step(0))", True),
        ("copy", "r=p\n read(r,r.step(0))", True),
        ("named", "read(t=p.step(0),p=p)", True),
        ("argument", "read(p,p.step(bump(p)))", (9,)),
        ("free", "read(p,bump(p))", True),
    ):
        yield "completed_" + name, prefix + "f(p,q *State) uint:\n " + body + "\n", conflict

    for name, body, conflict in (
        ("helper", "next++", False),
        ("defer", "defer { next++ }", True),
        ("indirect", "dst=&next\n *dst=0", True),
        ("view", "v=values.as_slice()\n v[0]=0", True),
    ):
        yield "completed_" + name, record + f"""State.helper() uint:
 {body}
 next
State.step() uint:
 next++
 helper()
f(p *State) uint:
 read(p,p.step())
""", conflict

    yield "completed_default", record + """State.step(i uint=1) uint:
 next+=i
 next
f(p *State) uint:
 read(p,p.step())
""", True
    yield "completed_pointer", record + """State.slot() *uint:
 next++
 &next
take(p *State,q *uint): p.next+=*q
f(p *State):
 take(p,p.slot())
""", True
    yield "completed_other_loan", prefix + """add(p *State,v *uint,t uint): p.next+=*v+t
f(p *State):
 add(p,&p.next,p.step(0))
""", True

    yield from explicit_receivers()


def explicit_receivers():
    if __package__:
        from .cases.evaluation import CASES
    else:
        from cases.evaluation import CASES

    fixture, = (case for case in CASES if case.name == "call_explicit_receiver")
    yield "explicit_receiver", fixture.code, False
    prefix = """struct Box: seq uint
bump(b *Box) uint { b.seq++; b.seq }
"""
    yield "explicit_receiver_same", prefix + """pair(a,b *Box,n uint): a.seq=b.seq+n
Box.run(): pair(self,self,bump(self))
""", [("E132", 4, 12)]
    yield "explicit_receiver_child", prefix + """pair(a *Box,b *uint,n uint): a.seq=*b+n
Box.run(): pair(self,&self.seq,bump(self))
""", [("E132", 4, 12)]
    yield "explicit_receiver_retained", prefix + """ref(b *Box) *uint: &b.seq
put(b *Box,n *uint): b.seq=*n
Box.run(): put(self,ref(self))
""", (12,)
    yield "explicit_receiver_replacement", prefix + """replace(b *Box) uint { *b=Box{4}; 1 }
put(b *Box,n uint): b.seq+=n
Box.run(): put(self,replace(self))
""", (12,)
    yield "explicit_receiver_projected_replace", """struct Item: n uint
Item.add(n uint): self.n+=n
struct Box: item Item
replace(b *Box) uint { b.item=Item{4}; 1 }
Box.run(): self.item.add(replace(self))
""", (12,)

    yield "explicit_receiver_local_name", """struct Box: n uint
step(self *Box,n uint) uint { self.n+=n; self.n }
bump(b *Box,n uint) uint: step(b,n)
put(b *Box,n uint): b.n+=n
Box.run(): put(self,bump(self,1))
""", False

    yield "explicit_receiver_nested", """struct Item: n uint
Item.add(n uint): self.n+=n
struct Box: seq,other uint,item Item
bump(b *Box,n uint) uint { b.seq+=n; b.seq }
put(b *Box,n uint): b.seq+=n
read(b *Box) uint: b.other
Box.run(c bool):
 put(self,bump(self,self.other))
 put(self,bump(self,read(self)))
 self.item.add(bump(self,self.seq))
 put(self,bump(self,if c: self.seq else: self.other))
 put(self,bump(self,self.seq+self.other))
""", [("E132", line, 2) for line in range(8, 13)]


def scalar_outputs():
    record = """struct Row: view str,n uint
struct Writer: dst bytes
write(w *Writer,r Row) uint:
 w.dst[0]=65
 r.n
f(dst bytes) uint:
 r=Row{dst[..] as str,7}
 w=Writer{dst}
"""
    call = " write(&w,r)\n"
    yield "record_output", record + call, False
    yield "record_output_named", record + " write(r=r,w=&w)\n", False
    yield "record_output_read", record + " _=w.dst.len\n" + call, False
    yield "record_output_view", record.replace(" r.n\nf", " r.view.len\nf") + call, True
    yield "record_output_borrow", record + " p=&r.n\n" + call, True
    yield "record_output_cast", record + " p=&(r as Row)\n" + call, True
    extra = record.replace("r Row) uint", "r Row,x *Writer) uint").replace(" r.n\nf", " x.dst[0]=77\n r.n\nf")
    yield "record_output_duplicate", extra + " write(&w,r,&w)\n", True
    loop = record + " for i..2: _=write(&w,r)\n 0\n"
    yield "record_output_invalidated", loop, [("E130", 9, 23)]
    yield "record_output_same", """struct Row: view str,n uint
write(w *Row,r Row) uint:
 w.n++
 r.n
f(dst bytes) uint:
 r=Row{dst[..] as str,7}
 write(&r,r)
""", True

    row = """struct Row: view str,n uint
write(dst bytes,v Row,out *uint):
 dst[0]=65
 *out=v.n
f(dst bytes):
 r=Row{dst[..] as str,7}
 x=0
"""
    for name, arg, conflict in (
        ("local", "dst,r,&x", False),
        ("named", "out=&x,v=r,dst=dst", False),
        ("field", "dst,r,&r.n", True),
    ):
        yield "output_" + name, row + f" write({arg})\n", conflict
    local = row + " write(dst,r,&x)\n"
    yield "output_read", local.replace("=v.n", "=v.n+v.view.len"), True
    yield "output_defer", local.replace(" dst[0]", " defer { _=v.view.len }\n dst[0]"), True
    alias = row.replace("out *uint", "out,other *uint") + " y=0\n write(dst,r,&x,&y)\n"
    yield "output_pair", alias, False
    yield "output_same", alias.replace("&y)", "&x)"), True
    saved = alias.replace("out,other", "out,a,b").replace(" *out=", " *a=0\n *b=1\n *out=")
    saved = saved.replace(" write(dst,r,&x,&y)", " a=&(y as uint)\n b=&y\n write(dst,r,&x,a,b)")
    yield "output_saved_pair", saved, True
    binary = saved.replace("out,a,b", "out uint,a,b").replace("*out=v.n", "_=out+v.n")
    yield "output_saved_binary", binary.replace("&x,a,b)", "x+1,a,b)"), True
    inputs = saved.replace("f(dst bytes)", "f(dst bytes,a,b *uint)").replace(" a=&(y as uint)\n b=&y\n", "")
    yield "output_inputs", inputs, False
    yield "output_rebound", inputs.replace(" y=0", " a=b"), True
    yield "output_rebound_cast", inputs.replace(" y=0", " q=&(a as *uint)\n *q=b"), True
    array = local.replace("*uint", "*uint[4]").replace("*out=", "(*out)[0]=").replace("x=0", "x uint[4]")
    yield "output_array", array, False
    yield "output_element", local.replace("x=0", "x uint[4]").replace("&x)", "&x[0])"), True

    held = """struct Row: view str,n uint
struct Host: pos *uint
make(p *uint) Host: Host{p}
Host.write(dst bytes,v Row,out *uint):
 dst[0]=65
 *pos=0
 *out=v.n
f(dst bytes):
 r=Row{dst[..] as str,7}
 x=0
 h=make(&x)
 h.write(dst,r,&x)
"""
    yield "output_receiver", held.replace("make(&x)", "Host{&x}"), True
    yield "output_returned", held, True
    yield "output_saved_scalar", held.replace("make(&x)", "make(&(x as uint))"), True
    array = held.replace("out *uint", "out *uint[4]").replace("*out=", "(*out)[0]=")
    array = array.replace("x=0", "x uint[4]").replace("f(dst bytes):", "f(dst bytes) uses mem:")
    for label, source in (("ptr", "x.ptr"), ("cast", "(x as uint[4]).ptr"), ("element", "&(x as uint[4])[0]")):
        yield "output_saved_" + label, array.replace("make(&x)", f"make({source})"), True
    view = array.replace("pos *uint", "pos bytes").replace("p *uint", "p bytes")
    view = view.replace("uint[4]", "byte[4]").replace("*pos=", "pos[0]=").replace("=v.n", "=v.n as byte")
    view = view.replace(" uses mem", "")
    yield "output_saved_bytes", view.replace("make(&x)", "make(bytes(x))"), True
    other = held.replace(" h=make(&x)", " y=0\n h=make(&y)")
    other = other.replace("out *uint", "out,extra *uint").replace(" *out=", " *extra=1\n *out=")
    other = other.replace(" h.write(dst,r,&x)", " p=&y\n h.write(dst,r,&x,p)")
    yield "output_receiver_pointer", other, True
    yield "output_receiver_cast", other.replace("p=&y", "p=&(y as uint)"), True
    base = held.replace("pos *uint", "pos bytes").replace("p *uint", "p bytes")
    base = base.replace("*pos=", "pos[0]=").replace("make(&x)", "make(dst)")
    yield "output_receiver_input", base, True
    receiver = base.replace("Host.write(", "write(h *Host,").replace(" pos[0]=", " h.pos[0]=")
    receiver = receiver.replace("f(dst bytes):", "Host.run(dst bytes):")
    receiver = receiver.replace(" h=make(dst)\n h.write(", " write(self,")
    yield "output_explicit_self", receiver, True
    expr = base.replace("out *uint", "out uint").replace("*out=v.n", "_=out+v.n")
    yield "output_receiver_binary", expr.replace("r,&x)", "r,x+1)"), True

    calc = """struct Row: view str,n uint
next(dst bytes) uint:
 dst[0]=66
 1
write(dst bytes,v Row,i uint):
 dst[0]=65
 _=v.n+i
f(dst bytes,n uint):
 r=Row{dst[..] as str,7}
"""
    for name, expr, conflict in (
        ("binary", "(n+1)*2", False),
        ("descriptor", "r.view.len+1", True),
        ("index", "(dst[0] as uint)+1", True),
        ("effect", "next(dst)+1", True),
    ):
        yield "output_" + name, calc + f" write(dst,r,{expr})\n", conflict


def scalar_iterations():
    setup = """struct Row: s str,n uint
read(v Row) uint: v.s.len
write(dst bytes,r Row):
 dst[0]=65
 xs=[1,2]
"""
    caller = """f(dst bytes):
 v=Row{dst[..] as str,1}
 write(dst,v)
"""
    for name, loop, conflict in (
        ("body", "for x in xs: _=x+r.n", False),
        ("filter", "for i,x in xs if r.n!=0: _=x+i", False),
        ("payload", "for x in r.s: _=r.n", True),
        ("predicate", "for x in xs if r.s.len!=0: _=x+r.n", True),
        ("iterate_read", "for x in xs: _=r.s.len+x", True),
        ("forward", "for x in xs: _=read(r)+x", True),
        ("deferred", "for x in xs { defer { _=r.s.len }; _=x+r.n }", True),
        ("invariant", "for x in xs inv r.s.len>0: _=x+r.n", True),
        ("element_shadow", "_=r.n\n for r in xs: _=r", True),
        ("index_shadow", "_=r.n\n for r,x in xs: _=x", True),
    ):
        yield "iteration_" + name, setup + " " + loop + "\n" + caller, conflict

    row = """import std/vec
struct Row: s str,n uint
struct Table: rows Vec<Row>
read(r Row) uint: r.s.len
write(t *Table,r Row) uses alloc:
 t.rows.clear()
 xs=[r.n,2]
"""
    run = """f(t *Table) uses alloc:
 write(t,t.rows[0])
"""
    for name, value, conflict in (("indexed", "r.n", False), ("indexed_view", "read(r)", True)):
        yield "iteration_" + name, row + f" for x in xs: _=x+{value}\n" + run, conflict


def indexed_owner():
    vector = "import std/vec\n"
    for name, other, body, conflict in (
        ("scalar_store", "Vec<uint>", "rows[0]=other.pop() ?? 0", False),
        ("pointer_store", "*Vec<uint>", "rows[0]=other.pop() ?? 0", True),
        ("scalar_index", "Vec<uint>", "_=other[rows.pop() ?? 0]", False),
        ("descriptor_index", "Vec<str>", "_=other[rows.pop() ?? 0]", (4,)),
        ("record_store", "Vec<Row>", "other[0].n=rows.pop() ?? 0", True),
    ):
        yield "indexed_" + name, vector + f"""struct Row: n uint
struct Pair: rows Vec<uint>,other {other}
Pair.update():
 {body}
""", conflict
    yield "indexed_parameter", vector + """struct Pair: rows,other Vec<uint>
update(p *Pair):
 p.rows[0]=p.other.pop() ?? 0
""", True


def scalar_stores():
    shape = """struct Pair: dst,next uint
step(p *Pair) uint:
 p.next+=1
 p.next
f(p *Pair):
 p.dst=step(p)
"""
    yield "store_sibling", shape, False
    yield "store_same", shape.replace("p.next+=", "p.dst+="), True
    yield "store_read_dst", shape.replace(" p.next\n", " p.dst\n"), True
    yield "store_expr", shape.replace("=step(p)", "=1+(step(p)%4)"), False
    yield "store_defer", shape.replace(" p.next+=", " defer {p.dst++}\n p.next+="), True
    yield "store_rebind", shape.replace(" p.dst=step", " q=Pair{}\n p=&q\n p.dst=step"), True
    yield "store_indirect", shape.replace(",next uint", ",next uint,slot *uint").replace("p.next+=", "*p.slot+="), True
    branch = shape.replace(" p.next+=1", " if p.next>8 { p.next=1 } else { p.next++ }")
    yield "store_branch", branch, False
    yield "store_hidden", branch.replace("p.next=1", "p.dst=1"), True
    nested = "bump(p *Pair) uint { p.next++; 1 }\n" + shape.replace(" p.next+=1", " n=bump(p)")
    yield "store_nested", nested, False
    yield "store_nested_same", nested.replace("p.next++", "p.dst++"), True
    yield "store_prior_address", shape.replace(" p.dst=step", " q=&p\n p.dst=step"), True
    loop = shape.replace("p.next+=1", "for i..4 { if i==p.next { p.next++; return i } }")
    yield "store_loop", loop, False
    yield "store_loop_dst", loop.replace("p.next++", "p.dst++"), True
    yield "store_loop_limit", loop.replace("i..4", "i..p.dst"), True
    yield "store_loop_filter", loop.replace("i..4", "i..4 if i!=p.dst"), True
    yield "store_loop_invariant", loop.replace("i..4", "i..4 inv i<=p.dst"), True
    mark = "mark(q *Pair,i uint): q.next+=i\n"
    yield "store_void", mark + shape.replace("p.next+=1", "mark(p,p.next)"), False
    reserve = mark + loop.replace("p.next++", "mark(p,i)")
    yield "store_loop_helper", reserve, False
    yield "store_loop_helper_dst", reserve.replace("q.next+=i", "q.dst+=i"), True
    yield "store_loop_helper_arg", reserve.replace("mark(p,i)", "mark(p,p.dst)"), True
    mixed = reserve.replace(": q.next+=i", " { defer {q.dst+=i}; q.next+=i }")
    yield "store_loop_helper_defer", mixed, True
    # Rescanning the writer body for every call would exhaust the scan budget.
    repeated = mark.replace("q.next+=i", "if i<=q.next: q.next=i+2 else: q.next+=i")
    repeated += shape.replace("p.next+=1", "mark(p,1)\n " * 23 + "mark(p,p.next)")
    yield "store_repeat", repeated, False
    yield "store_repeat_dst", repeated.replace("mark(p,p.next)", "mark(p,p.dst)"), True
    align = """struct Pair: dst,next uint
rounded(n uint) uint: align_up(n,8)
step(p *Pair,n uint) uint:
 a=if n==0: 8 elif n>16: 16 else: n
 p.next=rounded(p.next+a)
 p.next
f(p *Pair):
 p.dst=step(p,8)
"""
    yield "store_round", align, False
    write = "touch(p *Pair) uint { p.dst=3; 8 }\n"
    nested = align.replace("step(p *Pair", write + "step(p *Pair")
    yield "store_align_write", nested.replace("p.next=rounded(p.next+a)", "a=align_up(a,touch(p))\n p.next=a"), True
    yield "store_elif", align.replace("elif n>16: 16", "elif n>16 { p.dst=1; 16 }"), True
    yield "store_caller", align.replace("step(p,8)", "step(p,p.dst)"), True
    yield "store_shorthand", align.replace("f(p *Pair)", "f(use p *Pair)").replace("step(p,8)", "step(p,dst)"), True
    floats = shape.replace("uint", "f64").replace("p.next+=1", "p.next+=K")
    yield "store_constant", "const K=1.5\n" + floats, False
    yield "store_float", floats.replace("+=K", "+=1.5"), False
    shadow = """align_up(n,a uint) uint:
 for _..a: n++
 n
"""
    yield "store_shadowed_builtin", shadow + shape.replace("p.next+=1", "p.next=align_up(p.next,1)"), True
    indirect = """id(n uint) uint: n
"""
    indirect += shape.replace(" p.next\n", " g=id\n g(p.next)\n")
    yield "store_indirect_call", indirect, True

    frame = """struct Frame: dst,next uint, error str
set_error(f *Frame, msg str):
 if f.error.len == 0: f.error=msg
reserve(f *Frame,n uint) uint:
 if n>16 {set_error(f,"overflow");return f.next}
 f.next+=n
 f.next
update(f *Frame,n uint):
 f.dst=reserve(f,n)
"""
    yield "frame_slot_static_error", frame, False
    wide = frame.replace("struct Frame:", "struct Layout: wide bool\nstruct Frame: layout Layout,")
    wide = wide.replace(" if n>16", " n+=if f.layout.wide: 2 else: 1\n if n>16")
    wrap = "reserve_wrapped(f *Frame,n uint) uint: reserve(f,n)\n"
    wide = wide.replace("update(f", wrap + "update(f").replace(" f.dst=reserve(f,n)", " f.dst=reserve_wrapped(f,n)")
    yield "frame_slot_inline_projection", wide, False
    yield "frame_slot_same_field", frame.replace(" f.next+=n", " f.dst+=n"), True
    yield "frame_slot_whole_record", frame.replace(" f.next+=n", " *f=Frame{next=n}"), True
    overwrites = frame.replace("dst,next uint", "dst,next uint, ptr *uint").replace(" f.next+=n", " *f.ptr+=n")
    yield "frame_slot_indirect_write", overwrites, True
    yield "frame_slot_indirect_projection", wide.replace("layout Layout", "layout *Layout"), True
    dynamic = frame.replace("n uint) uint:", "n uint,msg str) uint:").replace("update(f *Frame,n uint)",
                                                                           "update(f *Frame,n uint,msg str)")
    dynamic = dynamic.replace('set_error(f,"overflow")', 'set_error(f,msg)').replace('reserve(f,n)', 'reserve(f,n,msg)')
    yield "frame_slot_dynamic_error", dynamic, True
