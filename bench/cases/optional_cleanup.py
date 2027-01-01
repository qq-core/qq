"""A scoped callback can skip a guarded write or see an earlier call's new address."""
from .implicit import _check, _run
from .optional_redirect import CASES as _REDIRECTS

_REPEAT = """invoke(n uint,f Fn()):
 if n>0: f()
 if n>1: f()
"""

_PAIR = """struct Slot: p *Leaf
struct Pair: left,right Slot
"""
_OWNERS = " a Leaf\n b Leaf\n"
_PRESENT_SLOT = _OWNERS + " p ?*Leaf=&a\n"
_EMPTY_SLOT = _OWNERS + " p ?*Leaf=none\n"
_ORDERED = " a Leaf\n mark=Leaf{4}\n b Leaf\n"
_MARKED = """fill(n uint) uses state:
""" + _ORDERED

_BOX_WRITE = """struct Box: p ?*Leaf
write(dst *?*Leaf):
 if x=*dst: x.n=7
fill(on bool) uses state:
 a Leaf
 h=Box{p=&a}
"""

_WHEN_PRESENT = """main() uses state:
 fill(true)
 assert(count==0)
 fill(false)
 assert(count==1&&trace==7)
"""

def _marked_trace(first, trace="474"):
    return f"""main() uses state:
 fill({first})
 assert(count==1&&trace==4)
 fill(2)
 assert(count=={len(trace)}&&trace=={trace})
"""

_REDIRECT = """fill(on bool) uses state:
 a=Leaf{5}; b Leaf
 p ?*Leaf=&a; first=true
"""

def _after_fill(last, owners):
    return _PAIR + """fill(n uint) uses state:
""" + owners + """ pair=Pair{Slot{&a},Slot{&b}}
 s ?*Slot=none
 invoke(2,|| {
  if q=s {q.p.n=7}
  s=&pair.left
  for i..n {
   if i==2 {return}
   if i==0 {s=none} else {s ??= &pair.right}
  }
  s=&pair.""" + last + """
 })
"""

def _ambiguous(name, code):
    return _check(name, _REPEAT + code, "err:E123", must_contain=("ambiguous first write",))

# The final two captures share a summary bit. Only p is reassigned.
_PADDING = "".join(f" i{i}=n\n" for i in range(62))
_READS = "".join(f"_=i{i}; " for i in range(62))

CASES = [
    _run("local_optional", """invoke(run bool,f Fn()): if run {f(); f()}
fill(run,write bool) uses state:
""" + _PRESENT_SLOT + """ q ?*Leaf=&b
 invoke(run,|| {if x=p {x.n=3}; p=none})
 defer: invoke(run,|| {if write {if x=q {x.n=7}}; q=none})
main() uses state:
 fill(false,true)
 assert(count==0)
 fill(true,false)
 assert(count==1&&trace==3)
 fill(true,true)
 assert(count==3&&trace==373)
"""),
    _run("optional_deferred_exits", _REPEAT + """struct Box: p ?*Leaf
fill(i uint) uses state:
""" + _EMPTY_SLOT + """ box=Box{p=&b}
 defer: invoke(1,|| {if x=p {x.n=3}; if y=box.p {y.n=7}})
 if i==0: return
 p=&a
 box.p=none
 if i==1: return
 p=none
 box.p=&b
main() uses state:
 fill(0)
 fill(1)
 fill(2)
 assert(count==3&&trace==737)
"""),
    _run("optional_first_fill", _REPEAT + """fill(n uint) uses state:
""" + _EMPTY_SLOT + """ invoke(n,|| {x=p; p ??= &a; p ??= &b; if q=x {q.n=5}})
main() uses state:
 fill(0)
 fill(1)
 assert(count==0)
 fill(2)
 assert(count==1&&trace==5)
"""),
    _run("optional_write_before_redirect", _REPEAT + """fill() uses state:
""" + _PRESENT_SLOT + """ invoke(2,|| {p=none; p ??= &b; if q=p {q.n=3}; p=&a})
main() uses state:
 fill()
 assert(count==1&&trace==3)
"""),
    _run("optional_copy_after_callback", _REPEAT + """fill(n uint,on bool) uses state:
 a Leaf
 p ?*Leaf=none
 invoke(n,|| {if on {p=&a}})
 saved=p
 invoke(1,|| {if x=saved {x.n=2}})
main() uses state:
 fill(0,true)
 fill(1,false)
 assert(count==0)
 fill(1,true)
 assert(count==1&&trace==2)
"""),
    _run("optional_stable_address", _REPEAT + """fill() uses state:
 a Leaf
 r=&a
 p ?*Leaf=none
 invoke(2,|| {if x=p {x.n=9}; p ??= r})
main() uses state:
 fill()
 assert(count==1&&trace==9)
"""),
    _run("optional_projected_copy", _REPEAT + """struct Box: other *Leaf,p ?*Leaf
fill(n uint) uses state:
""" + _OWNERS + """ box=Box{other=&b,p=&a}
 r=&box
 p ?*Leaf=none
 invoke(n,|| {p=r.p})
 if x=p {x.n=4}
main() uses state:
 fill(0)
 assert(count==0)
 fill(1)
 assert(count==1&&trace==4)
"""),
    _run("optional_copy_presence", _REPEAT + """struct Box: other *Leaf,p ?*Leaf
full(n uint) uses state:
""" + _OWNERS + """ box=Box{other=&b,p=&a}
 r=&box
 p ?*Leaf=&a
 invoke(n,|| {p=r.p})
 p ??= &b
 if x=p {x.n=5}
empty(n uint) uses state:
 b Leaf
 box=Box{other=&b,p=none}
 r=&box
 p ?*Leaf=none
 invoke(n,|| {p=r.p})
 if x=p {x.n=9}
main() uses state:
 empty(2)
 assert(count==0)
 full(0)
 full(2)
 assert(count==2&&trace==55)
"""),
    _run("optional_projected_address", _REPEAT + _PAIR + _MARKED + """ pair=Pair{left=Slot{p=&a},right=Slot{p=&b}}
 r=&pair.right
 s ?*Slot=none
 invoke(n,|| {s=r})
 if q=s {q.p.n=7}
""" + _marked_trace(0)),
    _run("optional_projected_reentry", _REPEAT + _PAIR + _MARKED + """ pair=Pair{left=Slot{p=&a},right=Slot{p=&b}}
 s ?*Slot=none
 defer: invoke(n,|| {if q=s {q.p.n=7}; s=&pair.right})
""" + _marked_trace(1)),
    _run("optional_last_field", _REPEAT + """struct Slot: p *Leaf
struct Holder: v *Slot
""" + _MARKED + """ first=Slot{p=&a}
 last=Slot{p=&b}
 h=Holder{&first}
 t=Holder{&last}
 s ?*Slot=none
 invoke(n,|| {if q=s {q.p.n=7}; s=h.v; s=t.v; return})
""" + _marked_trace(1)),
    _run("optional_exit_before_copy", _REPEAT + _PAIR + """struct Holder: other *Leaf,v *Slot
fill(skip bool,n uint) uses state:
 other Leaf
""" + _ORDERED + """ pair=Pair{Slot{&a},Slot{&b}}
 h=Holder{&other,&pair.right}
 r=&h
 s ?*Slot=none
 invoke(2,|| {if q=s {q.p.n=7}; for i..n {if skip {return}; _=i; s ??= r.v}})
main() uses state:
 fill(true,2)
 fill(false,0)
 assert(count==2&&trace==44)
 fill(false,2)
 assert(count==4&&trace==4474)
"""),
    _ambiguous("optional_return_after_fill", _after_fill("left", _OWNERS)),
    _run("optional_range_reentry", _REPEAT + _after_fill("right", _ORDERED) + """main() uses state:
 fill(0); fill(3)
 assert(count==4&&trace==7474)
"""),
    _ambiguous("optional_field_choice", """struct Slot: p *Leaf
struct Holder: v *Slot
fill(left bool) uses state:
""" + _OWNERS + """ l=Slot{p=&a}
 r=Slot{p=&b}
 one=Holder{&l}
 two=Holder{&r}
 s ?*Slot=none
 invoke(2,|| {if q=s {q.p.n=7}; s=if left: one.v else: two.v})
"""),
    _ambiguous("optional_record_choice", """struct Slot: p *Leaf
fill(left bool) uses state:
""" + _OWNERS + """ first=Slot{p=&a}
 last=Slot{p=&b}
 s ?*Slot=none
 invoke(2,|| {if q=s {q.p.n=7}; s=if left: &first else: &last})
"""),
    _ambiguous("optional_field_incoming_or_local", """struct Box: p ?*Leaf
fill(incoming Box,on bool) uses state:
 a Leaf
 box=incoming
 if on: box.p=&a
 p ?*Leaf=none
 invoke(1,|| {p=box.p})
 if q=p {q.n=7}
"""),
    _ambiguous("optional_nested_incoming", """struct Slot: p *Leaf
struct Holder: v *Slot
fill(incoming Holder,on bool) uses state:
 a Leaf
 local=Slot{&a}
 h=incoming
 if on: h.v=&local
 s ?*Slot=none
 invoke(2,|| {if q=s {q.p.n=7}; s=h.v})
"""),
    _ambiguous("optional_incoming_or_fill", """fill(incoming ?*Leaf) uses state:
 a Leaf
 p=incoming
 invoke(1,|| {p ??= &a; if q=p {q.n=7}})
"""),
    _ambiguous("optional_after_clear", """fill(clear bool) uses state:
""" + _PRESENT_SLOT + """ invoke(1,|| {if clear {p=none}})
 p ??= &b
 if x=p {x.n=5}
"""),
    _check("optional_global_or_fill", """mut g=Leaf{1}
invoke(on bool,f Fn() uses state) uses state: if on: f()
fill(on bool) uses state:
 a Leaf
 p ?*Leaf=none
 invoke(on,|| {p=&g})
 p ??= &a
 if x=p {x.n=7}
""", "err:E123", must_contain=("ambiguous first write",)),
    _ambiguous("optional_repeated_owners", """fill(on bool) uses state:
""" + _EMPTY_SLOT + """ invoke(2,|| {if x=p {x.n=5}; p=if on: &a else: &b})
"""),
    _run("optional_helper_order", _REPEAT + """write_clear(dst *?*Leaf):
 if x=*dst: x.n=7
 *dst=none
clear_write(dst *?*Leaf):
 *dst=none
 if x=*dst: x.n=3
fill(n uint) uses state:
""" + _PRESENT_SLOT + """ q ?*Leaf=&b
 invoke(n,|| {clear_write(&p)})
 defer: invoke(n,|| {write_clear(&q)})
direct() uses state:
""" + _PRESENT_SLOT + """ write_clear(&p)
 p ??= &b
 if x=p: x.n=5
main() uses state:
 fill(0)
 assert(count==0)
 fill(2)
 assert(count==1&&trace==7)
 direct()
 assert(count==3&&trace==757)
"""),
    _run("optional_helper_guard", _REPEAT + """write(dst *?*Leaf):
 if x=*dst: x.n=7
fill(on bool) uses state:
 a Leaf
 p ?*Leaf=none
 if !on: p=&a
 invoke(1,|| {write(&p)})
""" + _WHEN_PRESENT),
    _run("optional_helper_first_fill", _REPEAT + """clear(dst *?*Leaf): *dst=none
fill(n uint) uses state:
""" + _PRESENT_SLOT + """ invoke(n,|| {clear(&p); p ??= &b; if x=p {x.n=5}})
main() uses state:
 fill(0)
 assert(count==0)
 fill(2)
 assert(count==1&&trace==5)
"""),
    _run("optional_copy_chain", """visit(n uint,f Fn()):
 for i..n: f()
fill(n uint) uses state:
 a Leaf
 mark=Leaf{4}
 p ?*Leaf=none
 q ?*Leaf=none
 r ?*Leaf=none
 defer: visit(n,|| {if x=r {x.n=7}; r=q; q=p; p=&a})
main() uses state:
 fill(3)
 assert(count==1&&trace==4)
 fill(5)
 assert(count==3&&trace==447)
"""),
    _run("optional_skip_fill", _REPEAT + """fill() uses state:
""" + _EMPTY_SLOT + """ q ?*Leaf=&b
 invoke(2,|| {if x=q {x.n=3}; p ??= &a; if y=p {q ??= y}})
main() uses state:
 fill()
 assert(count==1&&trace==3)
"""),
    _run("optional_slot_address", _REPEAT + """struct Box: other *Leaf,p ?*Leaf
write(dst *?*Leaf):
 if x=*dst: x.n=7
 *dst=none
""" + _MARKED + """ h=Box{other=&b,p=&a}
 defer: invoke(n,|| {write(&h.p)})
""" + _marked_trace(0, "447")),
    _ambiguous("optional_rebound_binding", """fill(on bool) uses state:
""" + _PRESENT_SLOT + """ q ?*Leaf=none
 r=&b
 invoke(1,|| {if x=p {if on {x=r}; q=x}})
 if y=q: y.n=5
"""),
    _ambiguous("optional_live_redirect", """write(dst *?*Leaf):
 if x=*dst: x.n=7
""" + _REDIRECT + """ invoke(2,|| {if first {first=false; if on {p=&b} else {p=none}; return}; write(&p)})
"""),
    _ambiguous("optional_nested_redirect", _REDIRECT + """ invoke(2,|| {if first {first=false; if on {p=&b}; return}; invoke(1,|| {if x=p {x.n=7}})})
"""),
    _ambiguous("optional_helper_redirect", """choose(slot *?*Leaf,dst *Leaf,on bool):
 if on {*slot=dst} else {*slot=none}
""" + _REDIRECT + """ invoke(2,|| {if x=p {x.n=7}; if first {first=false; choose(&p,&b,on)}})
"""),
    _run("optional_helper_input_slot", _REPEAT + """choose(slot,src *?*Leaf,on bool):
 if on {*slot=*src} else {*slot=none}
fill(on bool) uses state:
 a=Leaf{5}; b Leaf
 p ?*Leaf=&a; q ?*Leaf=&b
 choose(&p,&q,on)
 invoke(1,|| {if x=p {x.n=7}})
main() uses state:
 fill(true)
 fill(false)
 assert(count==3&&trace==755)
"""),
    _ambiguous("optional_helper_receiver", """Leaf.install(slot *?*Leaf,on bool):
 if on {*slot=self} else {*slot=none}
fill(on bool) uses state:
 a=Leaf{5}; b Leaf
 p ?*Leaf=&a
 first=true
 invoke(2,|| {if x=p {x.n=7}; if first {first=false; b.install(&p,on); return}})
"""),
    _run("optional_helper_return", _REPEAT + """struct Pair: left *Leaf,right ?*Leaf
get(y *Pair) ?*Leaf: y.right
choose(slot *?*Leaf,dst ?*Leaf,on bool):
 if on {*slot=dst} else {*slot=none}
fill(on bool) uses state:
 a=Leaf{5}; b Leaf
 c=Leaf{8}; p ?*Leaf=&a; y=Pair{&c,&b}
 choose(&p,get(&y),on)
 invoke(1,|| {if x=p {x.n=7}})
main() uses state:
 fill(true)
 fill(false)
 assert(count==5&&trace==87585)
"""),
    _ambiguous("optional_helper_dereference", """read(src **?*Leaf) ?*Leaf: **src
choose(slot *?*Leaf,dst ?*Leaf,on bool):
 if on {*slot=dst} else {*slot=none}
""" + _REDIRECT + """ q ?*Leaf=&b; v=&q
 invoke(2,|| {if x=p {x.n=7}; if first {first=false; choose(&p,read(&v),on)}})
"""),
    _run("optional_helper_selected_field", _REPEAT + """struct Pair: left,right *Leaf
choose(slot *?*Leaf,src *Pair,on bool):
 if on {*slot=src.right} else {*slot=none}
fill(on bool) uses state:
 a=Leaf{5}; b=Leaf{6}; c Leaf
 p ?*Leaf=&a; y=Pair{&c,&b}
 choose(&p,&y,on)
 invoke(1,|| {if x=p {x.n=7}})
main() uses state:
 fill(true)
 fill(false)
 assert(count==4&&trace==7565)
"""),
    _run("optional_helper_after_clear", _REPEAT + _BOX_WRITE + """ first=true
 invoke(2,|| {if first {first=false; if on {h.p=none}; return}; write(&h.p)})
""" + _WHEN_PRESENT),
    _run("optional_deferred_slot", _REPEAT + _BOX_WRITE + """ defer: invoke(1,|| {write(&h.p)})
 if on: h.p=none
""" + _WHEN_PRESENT),
    _run("optional_fill_after_copy", _REPEAT + _MARKED + """ p ?*Leaf=none
 q ?*Leaf=&a
 invoke(n,|| {p=none; q=none; p=q; p ??= &b})
 if x=p: x.n=7
""" + _marked_trace(0)),
    _run("optional_nested_clear", _REPEAT + _BOX_WRITE + """ first=true
 invoke(2,|| {if first {first=false; if on {h.p=none}; return}; invoke(1,|| {write(&h.p)})})
""" + _WHEN_PRESENT),
    _run("optional_saved_slot", _REPEAT + """struct Box: pad uint,p ?*Leaf
write(slot *?*Leaf):
 if x=*slot: x.n=7
""" + _MARKED + """ p ?*Leaf=&a
 h=Box{pad=3,p=&b}
 local=&p
 field=&h.p
 invoke(n,|| {write(local); invoke(1,|| {write(field)})})
""" + _marked_trace(0, "4747")),
    _run("optional_indirect_clear", _REPEAT + """struct Box: pad uint,p ?*Leaf
write(slot *?*Leaf):
 if x=*slot: x.n=7
fill() uses state:
""" + _ORDERED + """ p ?*Leaf=&a
 c Leaf
 h=Box{pad=2,p=&c}
 invoke(1,|| {slot=&p; *slot=none; write(&p)})
 invoke(1,|| {slot=&h.p; *slot=none; h.p ??= &b; if y=h.p {y.n=7}})
main() uses state:
 fill()
 assert(count==2&&trace==74)
"""),
    _run("optional_present_arm", _REPEAT + """fill() uses state:
""" + _ORDERED + """ p ?*Leaf=none
 q ?*Leaf=&a
 invoke(2,|| {if x=q {p=x} else {p=&b}})
 if y=p: y.n=7
main() uses state:
 fill()
 assert(count==2&&trace==47)
"""),
    _ambiguous("optional_global_install", """mut g=Leaf{1}
maybe(run bool,f Fn() uses state) uses state: if run: f()
install(dst *?*Leaf) uses state: *dst=&g
fill(run bool) uses state:
 a Leaf
 p ?*Leaf=none
 maybe(run,|| {install(&p)})
 p ??= &a
 if x=p: x.n=7
"""),
    _run("optional_indirect_keep", _REPEAT + """fill(mode uint) uses state:
""" + _ORDERED + """ p ?*Leaf=&a
 q ?*Leaf=none
 if mode==0:
  invoke(2,|| {slot=&p; other=&q; *other=&a; *slot ??= &b; if x=*slot {x.n=7}})
 else:
  invoke(2,|| {slot=&p; if mode==2 {slot=&q}; *slot=&b; if x=*slot {x.n=7}})
main() uses state:
 fill(0)
 fill(1)
 fill(2)
 assert(count==6&&trace==477474)
"""),
    _run("optional_guarded_copy", _REPEAT + _MARKED + """ p ?*Leaf=none
 if n==2: p=&a
 q ?*Leaf=none
 invoke(n,|| {src=&p; dst=&q; if x=*src {_=x; *src ??= &b}; *dst=*src; if y=*dst {y.n=7}})
main() uses state:
 fill(1)
 fill(2)
 assert(count==3&&trace==447)
"""),
    _run("optional_failed_binding", _REPEAT + _MARKED + """ p ?*Leaf=none
 if n==2: p=&a
 invoke(n,|| {if x=p {_=x} elif n>0 {p ??= &b; if y=p {y.n=7}}})
main() uses state:
 fill(1)
 fill(2)
 assert(count==3&&trace==744)
"""),
    _run("optional_shared_bit", _REPEAT + """fill(n uint) uses state:
 mark=Leaf{4}
 b Leaf
 s=&b
 p ?*Leaf=none
""" + _PADDING + " invoke(n,|| {" + _READS + """p=s})
 if x=p: x.n=7
""" + _marked_trace(0)),
    *_REDIRECTS,
]
