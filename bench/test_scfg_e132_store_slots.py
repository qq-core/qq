"""Check assignment to a scalar field while evaluating its right side."""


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
