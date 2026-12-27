"""Check whether a scalar argument finishes before the outer call uses its pointer."""


def argument_evaluations():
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
