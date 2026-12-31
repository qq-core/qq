"""Only a write can arm a bare owner before a conditional close."""
from dataclasses import replace

from .implicit import _check, _run


def _ambiguous(name, source):
    return _check(name, source, "err:E123", must_contain=("helper may leave 'x' only conditionally closed",))


def _dispatch(action, local="x Leaf"):
    return f"""iface Handler: take(p *Leaf) uses state
struct Sink: n uint
Sink.take(p *Leaf): {action}
struct Closer: n uint
Closer.take(p *Leaf) uses state: p.close()
f(ok bool) uses state:
 {local}
 s=Sink{{7}}
 c=Closer{{0}}
 h Handler=&s
 if ok: h=&c
 h.take(&x)
"""


def _wide(slot):
    names = ",".join(f"a{i}" for i in range(slot))
    args = "0," * slot
    return f"""iface Handler: take({names} uint,p *Leaf) uses state
struct Sink: n uint
Sink.take({names} uint,p *Leaf): p.n=n
f() uses state:
 x Leaf
 s=Sink{{7}}
 h Handler=&s
 h.take({args}&x)
main() uses state:
 f()
 assert(count==1&&trace==7)
"""


_BOTH = """main() uses state:
 f(false)
 assert(count==0)
 f(true)
 assert(count==1)
"""
_MAYBE = """maybe(p *Leaf,on bool) uses state:
 if on: p.close()
"""
_FORWARD = """forward(p *Leaf,on bool) uses state: maybe(p,on)
f(ok bool) uses state:
 x Leaf
 forward(&x,ok)
"""


_PICK = """pick(p *Leaf) *Leaf: p
"""
_THROUGH = """f(ok bool) uses state:
 x Leaf
 maybe(pick(&x),ok)
"""


def _conservative(name, source):
    # An unbounded target can also retain the pointer. Require both diagnostics.
    case = _ambiguous(name, source)
    return replace(case, allow_extra=("E122",), must_contain=(*case.must_contain, "error[E122]"))


CASES = [
    _run("captured_subrecord_copy", """struct Link: p *Leaf
struct Pair: l,r Link
twice(f Fn()) {f(); f()}
fill() uses state:
 x Leaf
 y Leaf
 pair=Pair{Link{&x},Link{&y}}
 p=&pair.l
 twice(|| {p=&pair.r; p=p; p.p.n=7})
main() uses state:
 fill()
 assert(count==1&&trace==7)
"""),
    _run("captured_pointer_rebind", """struct Link: p *Leaf
invoke(f Fn(),run bool): if run {f(); f()}
fill(run bool) uses state:
 x Leaf
 a=Link{&x}
 p=&a
 invoke(|| {p=p; p.p.n=7},run)
main() uses state:
 fill(false)
 assert(count==0)
 fill(true)
 assert(count==1&&trace==7)
"""),
    _check("redirected_capture", """struct Link: p *Leaf
twice(f Fn()) {f(); f()}
fill() uses state:
 x Leaf
 y Leaf
 a=Link{&x}
 b=Link{&y}
 first=&a
 second=&b
 twice(|| {first.p.n=7; first=second})
""", "err:E123", must_contain=("ambiguous first write",)),
    _check("redirected_subrecord", """struct Link: p *Leaf
struct Pair: l,r Link
struct Box: first,second *Link
twice(f Fn()) {f(); f()}
fill() uses state:
 x Leaf
 y Leaf
 z Leaf
 pair=Pair{Link{&x},Link{&y}}
 other=Link{&z}
 h=Box{&pair.l,&other}
 h.second=&pair.r
 twice(|| {h.first.p.n=7; h.first=h.second})
""", "err:E123", must_contain=("ambiguous first write",)),
    _run("captured_inline_slot", """struct Link: tag byte,p *Leaf
struct Box: rows Link[2]
invoke(f Fn() uses panic,run bool) uses panic: if run: f()
fill(run bool) uses state panic:
 x Leaf
 y Leaf
 b=Box{[Link{3,&x},Link{4,&y}]}
 invoke(|| {b.rows[1].p.n=7},run)
main() uses state panic:
 fill(false)
 assert(count==0)
 fill(true)
 assert(count==1&&trace==7)
"""),
    _check("redirected_parent", """struct Link: p *Leaf
struct Box: first,second *Link
twice(f Fn()) {f(); f()}
fill() uses state:
 x Leaf
 y Leaf
 a=Link{&x}
 b=Link{&y}
 h=Box{&a,&b}
 twice(|| {h.first.p.n=7; h.first=h.second})
""", "err:E123", must_contain=("ambiguous first write",)),
    _run("fixed_array_result", """struct Box: data uint[3]
Box.close() uses state {count++; trace=data[1]}
pick(b *Box,i uint) *uint uses panic:
 y=i
 return &b.data[y]
fill(run bool) uses state panic:
 b Box
 if run: *pick(&b,1)=7
main() uses state panic:
 fill(false)
 assert(count==0)
 fill(true)
 assert(count==1&&trace==7)
"""),
    *[
        _run("pointer_parent_" + name, f"""struct Link: p *Leaf
struct Holder: first *Leaf,second *Link
invoke(f Fn(),run bool): if run: f()
fill(run bool) uses state:
 x Leaf
 y Leaf
 child=Link{{&y}}
 h=Holder{{&x,&child}}
 {body}
main() uses state:
 fill(false)
 assert(count==0)
 fill(true)
 assert(count==1&&trace==7)
""")
        for name, body in (
            ("local", "if run: h.second.p.n=7"),
            ("scoped", "invoke(|| {h.second.p.n=7},run)"),
            ("copied", "invoke(|| {q=h.second.p; q.n=7},run)"),
        )
    ],
    _run("captured_array_slots", """invoke(f Fn() uses panic,run bool) uses panic: if run: f()
fill(run bool,i uint) uses state panic:
 x Leaf
 y Leaf
 a=[&x]
 b=[&y]
 invoke(|| {a[0].n=3; b[i].n=7},run)
main() uses state panic:
 fill(false,0)
 assert(count==0)
 fill(true,0)
 assert(count==2&&trace==73)
"""),
    _check("captured_array_choice", """invoke(f Fn() uses panic) uses panic: f()
fill(i uint) uses state panic:
 x Leaf
 y Leaf
 a=[&x,&y]
 invoke(|| {a[i].n=7})
""", "err:E123", must_contain=("ambiguous first write",)),
    *[_check(f"deferred_owner_{kind}", f"""invoke(f Fn()): f()
fill(stop bool) uses state:
 {a}
 {b}
 p=&a
 defer: invoke(|| {{p.n=7}})
 if stop: return
 p=&b
""", "err:E123", must_contain=("ambiguous first write",))
      for kind, a, b in (("bare", "a Leaf", "b Leaf"),
                         ("live_first", "a=Leaf{2}", "b Leaf"),
                         ("live_last", "a Leaf", "b=Leaf{3}"))],
    _run("deferred_same_owner", """invoke(f Fn()): f()
struct Pair: left,right *Leaf
fill(stop bool) uses state:
 a Leaf
 b Leaf
 c Leaf
 first=Pair{&a,&b}
 p=&first
 defer: invoke(|| {p.left.n=7})
 if stop: return
 a.n=2
 second=Pair{&a,&c}
 p=&second
main() uses state:
 fill(true)
 fill(false)
 assert(count==2&&trace==77)
"""),
    _check("copied_return_choice", """mut item=Leaf{}
choose(p *Leaf,on bool) *Leaf uses state: if on: p else: &item
write(p *Leaf): p.n=7
f(on bool) uses state:
 x Leaf
 p=choose(&x,on)
 q=p
 write(q)
""", "err:E123", must_contain=("ambiguous first write",)),
    _run("exiting_catch", """attempt(p *Leaf,ok bool) *Leaf!stop:
 if !ok: fail stop
 p
write(p *Leaf): p.n=7
f(on bool) uses state:
 x Leaf
 write(attempt(&x,on) catch stop: return)
main() uses state:
 f(false)
 assert(count==0)
 f(true)
 assert(count==1&&trace==7)
"""),
    _run("returned_scalar_local", """struct In: a,b *Leaf
struct Out: left *Leaf,tag bool
pick(h *In,t bool) Out:
 stamp=!t
 return Out{tag=stamp left=h.a}
invoke(f Fn()): f()
trial(t bool) uses state:
 x Leaf
 y Leaf
 h=In{a=&x b=&y}
 r=pick(&h,t)
 assert(r.tag!=t)
 p=r.left
 invoke(|| {p.n=7})
main() uses state:
 trial(false)
 trial(true)
 assert(count==2&&trace==77)
"""),
    _run("returned_pointer_local", """invoke(f Fn()): f()
struct Pair: a,b *Leaf
struct Out: left,right *Leaf
pick(h *Pair) Out:
 p=h.a
 return Out{right=h.b left=p}
trial() uses state:
 x Leaf
 y Leaf
 h=Pair{a=&x b=&y}
 result=pick(&h)
 p=result.left
 invoke(|| {p.n=7})
main() uses state:
 trial()
 assert(count==1&&trace==7)
"""),
    _check("returned_pointer_redirect", """invoke(f Fn()): f()
struct Pair: a,b *Leaf
struct Out: left *Leaf,tag uint
redirect(h *Pair,t bool) uint:
 if t: h.a=h.b
 return 1
pick(h *Pair,t bool) Out:
 stamp=redirect(h,t)
 return Out{tag=stamp left=h.a}
trial(t bool) uses state:
 x Leaf
 y Leaf
 h=Pair{a=&x b=&y}
 result=pick(&h,t)
 p=result.left
 invoke(|| {p.n=7})
""", "err:E123", must_contain=("ambiguous first write",)),
    _run("returned_record_exits", """struct Pair: a,b *uint
pick(x,y *Leaf,t bool) Pair:
 if t: return Pair{b=&y.n,a=&x.n}
 Pair{a=&x.n,b=&y.n}
invoke(f Fn()): f()
trial(t bool) uses state:
 x Leaf
 y Leaf
 pair=pick(&x,&y,t)
 p=pair.a
 invoke(|| {*p=7})
main() uses state:
 trial(false)
 trial(true)
 assert(count==2&&trace==77)
"""),
    _check("returned_record_choice", """struct Pair: a,b *uint
pick(x,y *Leaf,t bool) Pair:
 if t: return Pair{b=&y.n,a=&x.n}
 Pair{a=&y.n,b=&x.n}
trial(t bool) uses state:
 x Leaf
 y Leaf
 pair=pick(&x,&y,t)
 *pair.a=7
""", "err:E123", must_contain=("ambiguous first write",)),
    _run("returned_record_address", """struct Pair: left,right *Leaf
get(p *Pair) *Pair: p
write(p *Leaf): p.n=7
f() uses state:
 x Leaf
 y Leaf
 h=Pair{&x,&y}
 write(get(&h).right)
main() uses state:
 f()
 assert(count==1&&trace==7)
"""),
    _check("joined_pointer_rebind", """mut item=Leaf{}
write(p *Leaf): p.n=7
f(on bool) uses state:
 x Leaf
 p=&x
 if on: p=&item
 write(p)
""", "err:E123", must_contain=("ambiguous first write",)),
    _check("partial_projected_destination", """mut item=Leaf{}
struct Pair: left,right *Leaf
write(p *Leaf): p.n=7
f(on bool) uses state:
 x Leaf
 y Leaf
 write((if on: Pair{&x,&y} else: Pair{&item,&y}).left)
""", "err:E123", must_contain=("ambiguous first write",)),
    _run("shared_projected_destination", """mut item=Leaf{}
struct Pair: left,right *Leaf
write(p *Leaf): p.n=7
f(on bool) uses state:
 x Leaf
 y Leaf
 pair=if on: Pair{&x,&y} else: Pair{&item,&y}
 write(pair.right)
main() uses state:
 f(false)
 f(true)
 assert(count==2&&trace==77)
"""),
    _run("guarded_same_owner", """attempt(p *Leaf,ok bool) *Leaf!stop:
 ok else fail stop
 p
write(p *Leaf): p.n=7
f(on bool) uses state:
 x Leaf
 write(attempt(&x,on) catch stop: &x)
main() uses state:
 f(false)
 f(true)
 assert(count==2&&trace==77)
"""),
    _check("partial_direct_pointer", """mut item=Leaf{}
write(p *Leaf): p.n=7
f(on bool) uses state:
 x Leaf
 write(if on: &x else: &item)
""", "err:E123", must_contain=("ambiguous first write",)),
    _check("partial_named_pointer", """mut item=Leaf{}
choose(p *Leaf,on bool) *Leaf uses state: if on: p else: &item
write(p *Leaf): p.n=7
f(on bool) uses state:
 x Leaf
 p=choose(&x,on)
 write(p)
""", "err:E123", must_contain=("ambiguous first write",)),
    _check("mixed_catch_pointer", """attempt(p *Leaf,ok bool) *Leaf!stop:
 ok else fail stop
 p
write(p *Leaf): p.n=7
f(on bool) uses state:
 x Leaf
 y Leaf
 write(attempt(&x,on) catch stop: &y)
""", "err:E123", must_contain=("ambiguous first write",)),
    _run("trust_pointer", """write(p *Leaf): p.n=7
f() uses state:
 x Leaf
 write(trust { &x })
main() uses state:
 f()
 assert(count==1&&trace==7)
"""),
    _run("returned_pointer_field", """struct Pair: left,right *Leaf
wrap(a,b *Leaf) Pair: Pair{a b}
write(p *Leaf): p.n=7
f() uses state:
 x Leaf
 y Leaf
 write(wrap(&x,&y).right)
main() uses state:
 f()
 assert(count==1&&trace==7)
"""),
    _ambiguous("returned_receiver", _PICK + """Leaf.take(on bool) uses state:
 if on: self.close()
 else: n=7
f(ok bool) uses state:
 x Leaf
 pick(&x).take(ok)
"""),
    _run("returned_bare_close", _PICK + _MAYBE + _THROUGH + _BOTH),
    _ambiguous("returned_write_or_close", _PICK + _MAYBE + " else: p.n=7\n" + _THROUGH),
    _run("returned_first_write", _PICK + """write(p *Leaf): p.n=7
f() uses state:
 x Leaf
 write(pick(&x))
main() uses state:
 f()
 assert(count==1&&trace==7)
"""),
    _check("joined_pointer_first_write", """write(p *Leaf): p.n=7
f(on bool) uses state:
 x Leaf
 y Leaf
 write(if on: &x else: &y)
""", "err:E123", must_contain=("ambiguous first write",)),
    _run("forward_bare_close", _MAYBE + _FORWARD + _BOTH),
    _ambiguous("forward_write_or_close", _MAYBE + " else: p.n=7\n" + _FORWARD),
    _ambiguous("joined_conditional_close", _MAYBE + """f(write,ok bool) uses state:
 x Leaf
 if write: x.n=1
 maybe(&x,ok)
"""),
    _ambiguous("receiver_write_or_close", """Leaf.take(on bool) uses state:
 if on: self.close()
 else: n=7
f(on bool) uses state:
 x Leaf
 x.take(on)
"""),
    _run("iface_bare_read_or_close", _dispatch("_=p.n") + _BOTH),
    _ambiguous("iface_live_read_or_close", _dispatch("_=p.n", "x=Leaf{1}")),
    _ambiguous("iface_write_or_close", _dispatch("p.n=n")),
    _conservative("iface_unknown", """iface Handler: take(p *Leaf)
f(h Handler) uses state:
 x Leaf
 h.take(&x)
"""),
    _run("iface_last_input_bit", _wide(62)),
    _conservative("iface_first_wide_input", _wide(63)),
]
