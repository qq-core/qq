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
