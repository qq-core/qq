"""A slot may change between visits. Only writes to the pending owner arm its cleanup."""
from .implicit import _check, _run

_INVOKE = """invoke(n uint,f Fn()):
 for i..n: f()
"""
_TAKE = _INVOKE + """take(dst *?*Leaf):
 if x=*dst: x.n=7
 *dst=none
"""

_CHOOSE = """choose(slot *?*Leaf,dst *Leaf,on bool):
 if on {*slot=dst} else {*slot=none}
"""
_FILL = """fill(n uint,on bool) uses state:
 a Leaf
 mark=Leaf{4}
 b=Leaf{6}
 first=true
"""
_SLOT = _INVOKE + _CHOOSE + _FILL + " p ?*Leaf=&a\n"

_DEREF = _INVOKE + """struct Row: left *Leaf,inner Cell
struct Cell: pad uint,right ?*Leaf
read(row **Row) ?*Leaf: (*row).inner.right
choose(slot *?*Leaf,dst ?*Leaf,on bool):
 if on {*slot=dst} else {*slot=none}
"""

_PAIR = _INVOKE + """struct Pair: pad,right uint
Pair.close() uses state: record(right)
choose(slot *?*uint,dst *uint,on bool):
 if on {*slot=dst} else {*slot=none}
fill(n uint,on bool) uses state:
 a Pair
 mark=Leaf{4}
 b=Pair{1,6}
"""


_ARGUMENT = """struct Row: left,right *Leaf
invoke_row(n uint,src Row,f Fn(Row)):
 if n>0: f(src)
choose(dst *?*Leaf,row Row,on bool):
 if on {*dst=row.right} else {*dst=none}
fill(n uint,change,on bool) uses state:
 c=Leaf{3}
 d=Leaf{2}
 a Leaf
 mark=Leaf{4}
"""
_INPUT = """ row=Row{left=&c right=&b}
 p ?*Leaf=none
 src=Row{left=&a right=&d}
"""

_MAYBE = "invoke(on bool,f Fn()): if on: f()\n"
_ROUTE = "forward(f Fn()): f()\ninvoke(f Fn(),on bool):\n"
_SAVED = "|| {x=p; p=&b; if q=x {q.n=7}}"

def _visits(name, source, checks):
    code = source + "main() uses state:\n"
    for args, digits in checks:
        code += f" count=0; trace=0\n fill({args})\n assert(count=={len(digits)}&&trace=={digits})\n"
    return _run("optional_" + name, code)


def _ambiguous(name, source):
    return _check("optional_" + name, source, "err:E123", must_contain=("ambiguous first write",))


# The first call replaces the slot and exits. Later calls write to b or skip.
_HEAD = [("0,true", "64"), ("1,true", "64"), ("2,false", "64"), ("3,true", "74")]

_BIND = """fill(on bool) uses state:
 a Leaf
 mark=Leaf{4}
 b Leaf
 p ?*Leaf=&a
"""

_ONCE = "invoke(f Fn()): f()\n" + _BIND

# Follow an unconditional chain long enough to test the traversal past eight hops.
_FORWARD = "call0(f Fn()):\n f()\n f()\n" + "".join(
    f"call{i}(f Fn()): call{i-1}(f)\n" for i in range(1, 13)
)

_SLOTS = _INVOKE + """fill(on bool,n uint) uses state:
 a Leaf
 mark=Leaf{4}
 b Leaf
 p ?*Leaf=&a
 q ?*Leaf=none
"""
_LIVE_SLOTS = _SLOTS.replace(" a Leaf", " a=Leaf{2}")
_CHOOSE_SLOT = """ r ?*Leaf=none
 invoke(n,|| {
  slot=&q
  if on {slot=&r}
  on=!on
  if x=p {*slot=x}
"""
_SELECT = _CHOOSE_SLOT + """  *slot ??= &b
  if y=*slot {y.n=7}
"""
_ALTERNATE = [("false,0", "42"), ("true,1", "47"), ("false,2", "747"), ("true,3", "747")]
_MEMBER = _INVOKE + """struct Item: p ?*Leaf,n uint
Item.close() uses state: record(n+1)
struct Holder: v *?*Leaf
Holder.clear(): *self.v=none
Holder.maybe(on bool): if on: *v=none
"""

CASES = [
    _visits("bound_after_forward", _FORWARD + """struct Row: left,right uint
Row.close() uses state: record(right)
fill(on bool) uses state:
 a Row
 mark=Leaf{4}
 b Row
 p ?*uint=&a.left
 call12(|| {p=none; if on {return}; p ??= &b.right})
 _=on
 if y=p {*y=6; y=&a.right; *y=7}
""", [("true", "4"), ("false", "647")]),
    _visits("bound_after_call", _ONCE + """ invoke(|| {p=none; if on {p=&b; return}; p ??= &b})
 if y=p {_=on; y.n=6; y.n=7}
""", [("true", "74"), ("false", "74")]),
    _ambiguous("bound_after_skip", _ONCE + """ invoke(|| {if on {return}; p=none; p ??= &b})
 if y=p: y.n=7
main() uses state: fill(true)
"""),
    _visits("field_entry", _INVOKE + """struct Box: pad uint,dst ?*Leaf
fill(n uint,clear bool) uses state:
 a Leaf
 mark=Leaf{4}
 h=Box{pad=1,dst=none}
 r=&h
 invoke(n,|| {
  if x=r.dst {x.n=6}
  if clear {r.dst=none} else {r.dst ??= &a}
 })
""", [("0,false", "4"), ("1,false", "4"), ("2,false", "46"), ("3,true", "4")]),
    _visits("field_take_refill", _TAKE + """struct Box: dst ?*Leaf
fill(n uint,stop bool) uses state:
 mark=Leaf{4}
 b Leaf
 h=Box{dst=none}
 defer: invoke(n,|| {take(&h.dst); h.dst ??= &b; if stop {return}; if x=h.dst {x.n=6}})
""", [("1,true", "4"), ("2,true", "74"), ("1,false", "64"), ("2,false", "64")]),
    _visits("field_inline_alias", _INVOKE + """struct Box: pad uint,dst ?*Leaf
struct Outer: pad uint,inner Box
fill(n uint) uses state:
 mark=Leaf{4}
 b Leaf
 o=Outer{pad=2,inner=Box{pad=1,dst=none}}
 q=&o.inner
 invoke(n,|| {if x=q.dst {x.n=6}; o.inner.dst ??= &b})
""", [("1", "4"), ("2", "64")]),
    _visits("field_distinct_bases", _INVOKE + """struct Box: dst ?*Leaf
fill(n uint) uses state:
 mark=Leaf{4}
 a Leaf
 b Leaf
 h=Box{dst=none}
 z=Box{dst=none}
 r=&h
 s=&z
 invoke(n,|| {if x=s.dst {x.n=6}; r.dst ??= &a; s.dst ??= &b})
""", [("1", "4"), ("2", "64")]),
    _ambiguous("field_indirect_alias", _INVOKE + """struct Box: pad uint,dst ?*Leaf
struct Outer: inner *Box
fill(n uint) uses state:
 b Leaf
 h=Box{pad=1,dst=none}
 o=Outer{inner=&h}
 q=&h
 first=true
 invoke(n,|| {if first {o.inner.dst=&b; first=false; return}; if x=q.dst {x.n=6}})
"""),
    _visits("guarded_once", _MAYBE + _BIND + """ invoke(on,|| {if q=p {q.n=2}; p=&b; if q=p {q.n=7}})
""", [("false", "4"), ("true", "742")]),
    _visits("saved_once", _ROUTE + """ if on {defer: forward(f); return}
 f()
""" + _BIND.replace(" a Leaf", " a=Leaf{5}") +
            f" defer: invoke({_SAVED},on)\n", [("false", "47"), ("true", "47")]),
    _ambiguous("saved_reentry", _ROUTE + """ defer: forward(f)
 if on: return
 f()
""" + _BIND + f" invoke({_SAVED},on)\n"),
    _visits("field_empty_receiver", _INVOKE + """struct Row: left *Leaf,right ?*Leaf
Row.choose(dst *?*Leaf,on bool):
 if on {*dst=right} else {*dst=none}
fill(n uint,on bool) uses state:
 a=Leaf{5}
 mark=Leaf{4}
 b Leaf
 row=Row{left=&b right=none}
 p ?*Leaf=&a
 first=true
 invoke(n,|| {if first {first=false; row.choose(&p,on); return}; if x=p {x.n=7}})
""", [("0,true", "45"), ("2,true", "45"), ("2,false", "45")]),
    _visits("field_value_sibling", _INVOKE + """struct Row: left *Leaf,pad uint,right *Leaf
choose(dst *?*Leaf,row Row,on bool):
 if on {*dst=row.right} else {*dst=none}
""" + _FILL + """ row=Row{left=&a pad=1 right=&b}
 p ?*Leaf=none
 invoke(n,|| {
  invoke(1,|| {if x=p {x.n=7}})
  if first {first=false; choose(&p,row,on)}
 })
""", _HEAD),
    _visits("field_empty_loop", _INVOKE + """struct Slot: pad uint,p ?*Leaf
read(p ?*Leaf) ?*Leaf: p
fill(n uint) uses state:
 mark=Leaf{4}
 b Leaf
 h=Slot{pad=2 p=none}
 invoke(n,|| {
  while x=read(h.p) {
   q ?*Leaf=x
   q ??= &b
   if y=q {y.n=7}
   break
  }
 })
""", [("2", "4")]),
    _visits("value_after_redirect", _INVOKE + """struct Row: left *Leaf,pad uint,right *Leaf
choose(dst *?*Leaf,row Row,on bool):
 if on {*dst=row.right} else {*dst=none}
fill(n uint,change,on bool) uses state:
 a Leaf
 mark=Leaf{4}
 b=Leaf{6}
 row=Row{left=&b pad=1 right=&a}
 r=&row
 p ?*Leaf=none
 first=true
 invoke(n,|| {
  if first {
   first=false
   if change: r.right=r.left
   return
  }
  choose(&p,row,on)
  if x=p {x.n=7}
 })
""", [("1,false,true", "64"), ("2,false,true", "647"), ("2,true,true", "74"), ("3,false,false", "64")]),
    _run("optional_array_refill", """struct Box: p ?*Leaf
invoke(n uint,f Fn() uses panic) uses panic:
 for i..n: f()
fill(n uint) uses state panic:
 a=Leaf{5}
 b Leaf
 table=[&a,&b]
 h=Box{p=none}
 invoke(n,|| {if x=h.p {x.n=7}; h.p=table[1]})
main() uses state panic:
 fill(1)
 assert(count==1&&trace==5)
 count=0; trace=0
 fill(2)
 assert(count==2&&trace==75)
"""),
    _visits("argument_select", _ARGUMENT + """ b Leaf
""" + _INPUT + """ invoke_row(n,src,|v| {
  if change {row.right=v.left}
  choose(&p,row,on)
  if x=p {x.n=7}
 })
""", [("0,true,true", "423"), ("1,true,false", "423"), ("1,true,true", "4723"), ("1,false,true", "7423")]),
    _visits("argument_nested", _INVOKE + _ARGUMENT + """ b=Leaf{6}
""" + _INPUT + """ invoke_row(n,src,|v| {
  if change {row.right=v.left}
  choose(&p,row,on)
  invoke(1,|| {if x=p {x.n=7}})
 })
""", [("0,true,true", "6423"), ("1,true,false", "6423"), ("1,true,true", "64723"), ("1,false,true", "7423")]),
    _visits("entry_refill", _TAKE + """fill(n uint,stop bool) uses state:
 mark=Leaf{4}
 b Leaf
 p ?*Leaf=none
 defer: invoke(n,|| {take(&p); p ??= &b; if stop {return}; if x=p {x.n=6}})
""", [("0,false", "4"), ("1,true", "4"), ("2,true", "74"), ("1,false", "64"), ("2,false", "64")]),
    _visits("entry_sibling", _TAKE + """struct View: left,right ?*Leaf
fill(n uint) uses state:
 a Leaf
 mark=Leaf{4}
 b Leaf
 h=View{&a,&b}
 invoke(n,|| {take(&h.right)})
""", [("0", "4"), ("1", "74"), ("2", "74")]),
    _visits("redirect_before_return", _SLOT + """ invoke(n,|| {
  if first {first=false; choose(&p,&b,on); return}
  if x=p: x.n=7
 })
""", _HEAD),
    _visits("redirect_before_binding", _SLOT + """ invoke(n,|| {
  if first {first=false; choose(&p,&b,on)}
  if x=p: x.n=7
 })
""", [("0,true", "64"), ("1,true", "74"), ("2,false", "64")]),
    _visits("redirect_after_clear", _SLOT + """ invoke(n,|| {
  if first {first=false; p=none; return}
  if x=p: x.n=7
  choose(&p,&b,on)
 })
""", [("2,true", "64"), ("3,true", "74"), ("3,false", "64")]),
    _visits("redirect_nested_visit", _SLOT + """ visits=n-1
 invoke(2,|| {
  invoke(visits,|| {if x=p {x.n=7}})
  visits=1
  if first {first=false; choose(&p,&b,on); return}
 })
""", [("1,true", "74"), ("2,true", "747"), ("2,false", "647")]),
    _visits("redirect_sibling", _INVOKE + _CHOOSE + """struct Box: pad uint,p,other ?*Leaf
""" + _FILL + """ c Leaf
 h=Box{pad=3 p=&a other=&c}
 invoke(n,|| {
  if x=h.p: x.n=7
  if first {first=false; choose(&h.p,&b,on); return}
 })
""", [("0,true", "64"), ("1,true", "647"), ("2,false", "647"), ("2,true", "747")]),
    _visits("redirect_offset", _PAIR + """ p ?*uint=&a.right
 first=true
 invoke(n,|| {
  if x=p: *x=7
  if first {first=false; choose(&p,&b.right,on); return}
 })
""", [("0,true", "64"), ("1,true", "647"), ("2,false", "647"), ("2,true", "747")]),
    _visits("redirect_shared_flag", _PAIR + """ h=View{pad=3 other=&a.pad p=&a.right}
 first=true
 invoke(n,|| {
  if first {first=false; choose(&h.p,&b.right,on); return}
  if x=h.p: *x=7
 })
struct View: pad uint,other,p ?*uint
""", _HEAD),
    _visits("loop_binding", _INVOKE + """fill(n uint,on bool) uses state:
 a Leaf
 mark=Leaf{4}
 b Leaf
 p ?*Leaf=none
 if on {p=&a}
 invoke(n,|| {
  while x=p {
   q ?*Leaf=x
   q??=&b
   if y=q {y.n=7}
   break
  }
 })
""", [("0,true", "4"), ("1,false", "4"), ("2,true", "47")]),
    _ambiguous("redirect_second_argument", _DEREF + """second(decoy,row **Row) ?*Leaf: read(row)
fill(n uint,on bool) uses state:
 a=Leaf{5}; spare=Leaf{5}
 b Leaf
 c=Leaf{8}
 row=Row{left=&spare inner=Cell{pad=2 right=&b}}
 q=&row
 other=Row{left=&spare inner=Cell{pad=2 right=&c}}
 r=&other
 p ?*Leaf=&a
 first=true
 invoke(n,|| {
  if x=p: x.n=7
  if first {first=false; choose(&p,second(&r,&q),on)}
 })
"""),
    _visits("redirect_deref_field", _DEREF + """fill(n uint,on bool) uses state:
 a=Leaf{5}
 b=Leaf{6}
 c Leaf
 row=Row{left=&c inner=Cell{pad=2 right=&b}}
 q=&row
 p ?*Leaf=&a
 first=true
 invoke(n,|| {
  if x=p: x.n=7
  if first {first=false; choose(&p,read(&q),on)}
 })
""", [("0,true", "65"), ("1,true", "67"), ("2,false", "67"), ("2,true", "77")]),
    _ambiguous("redirect_two_pending", _INVOKE + _CHOOSE + """fill(on bool) uses state:
 a Leaf
 b Leaf
 p ?*Leaf=&a
 first=true
 invoke(2,|| {if x=p {x.n=7}; if first {first=false; choose(&p,&b,on)}})
"""),
    _ambiguous("redirect_between_writes", _SLOT + """ invoke(n,|| {
  if first {first=false; if on {if x=p {x.n=7}}; choose(&p,&b,on)}
  if y=p: y.n=7
 })
"""),
    _visits("redirect_projected_helper", _INVOKE + """struct Slot: pad uint,p ?*Leaf
write(slot *?*Slot):
 if x=*slot: if y=x.p {y.n=7}
""" + _FILL + """ left=Slot{2,&a}
 right=Slot{3,&b}
 p ?*Slot=&left
 invoke(2,|| {
  if first {first=false; invoke(n,|| {if on {p=&right} else {p=none}}); return}
  if n<3 {invoke(1,|| {write(&p)})}
 })
""", [("0,true", "647"), ("1,true", "74"), ("2,false", "64"), ("3,true", "64")]),
    _visits("redirect_projected_binding", _INVOKE + """struct Slot: p *Leaf
""" + _FILL + """ left=Slot{&a}
 right=Slot{&b}
 p ?*Slot=&left
 invoke(2,|| {
  if first {first=false; if n>0 {if on {p=&right} else {p=none}}}
  if x=p: x.p.n=7
 })
""", [("0,true", "647"), ("1,true", "74"), ("2,false", "64")]),
    _ambiguous("redirect_projected_pending", _INVOKE + """struct Slot: p *Leaf
fill(on bool) uses state:
 a Leaf
 b Leaf
 left=Slot{&a}
 right=Slot{&b}
 p ?*Slot=&left
 invoke(2,|| {if on {p=&right}; if x=p {x.p.n=7}})
"""),
    _visits("redirect_inner_empty", _INVOKE + """struct Box: q ?*Leaf
write(slot *?*Box):
 if x=*slot: if y=x.q {y.n=7}
fill(n uint,empty bool) uses state:
 a Leaf
 mark=Leaf{4}
 h=Box{q=&a}
 if empty {h.q=none}
 p ?*Box=&h
 invoke(n,|| {write(&p); p=none})
""", [("0,false", "4"), ("1,true", "4"), ("2,false", "47")]),
    _ambiguous("redirect_inner_choice", _INVOKE + """struct Box: q ?*Leaf
write(slot *?*Box):
 if x=*slot: if y=x.q {y.n=7}
fill(n uint,on bool) uses state:
 a Leaf
 b Leaf
 h=Box{q=&a}
 if on {h.q=&b}
 p ?*Box=&h
 invoke(n,|| {write(&p); p=none})
"""),
    # The first write to q can occur on the second visit. Only the next load sees it.
    _visits("saved_slot_next", _SLOTS + """ invoke(n,|| {
  slot=&p
  if on {slot=&q}
  on=!on
  if y=q {y.n=7}
  if x=p {*slot=x}
  *slot ??= &b
 })
""", [("false,2", "4"), ("false,3", "47"), ("true,1", "4"), ("true,2", "47")]),
    _visits("saved_slot_clear", _LIVE_SLOTS + _SELECT + """  p=none
 })
""", _ALTERNATE),
    _ambiguous("saved_slot_two_pending", _SLOTS + _SELECT + """  p=none
 })
"""),
    _visits("saved_slot_defer", _LIVE_SLOTS + _SELECT + """  defer: p=none
 })
""", _ALTERNATE),
    _visits("saved_slot_helper", """reset(src *?*Leaf): *src=none
""" + _LIVE_SLOTS + " src=&p\n" + _SELECT + """  reset(src)
 })
""", _ALTERNATE),
    *[_visits("saved_slot_member" + suffix, holder + """reset(src *?*Leaf): *src=none
fill(on bool,n uint) uses state:
 mark=Leaf{4}
 b Item
 h=Holder{&b.p}
 invoke(n,|| {
  if on {reset(h.v)} else {h.clear()}
 })
""", [("false,0", "4"), ("true,1", "14"), ("false,2", "14")])
      for suffix, holder in (("", _MEMBER),
                             ("_alias", _MEMBER.replace("*self.v=none", "\n  dst=v\n  reset(dst)")))],
    *[_ambiguous("saved_slot_partial_" + key, _MEMBER + """maybe(src *?*Leaf,on bool): if on: *src=none
fill(on bool,n uint) uses state:
 b Item
 h=Holder{&b.p}
 invoke(n,|| {ACTION})
""".replace("ACTION", action))
      for key, action in (("helper", "maybe(h.v,on)"), ("method", "h.maybe(on)"))],
    # A write to b still counts when the selected slot points to a.
    _visits("saved_slot_independent", _LIVE_SLOTS + _CHOOSE_SLOT + """  *slot ??= &b
  if on {b.n=8}
  if y=*slot {y.n=7}
  p=none
 })
""", [("true,1", "47"), ("false,1", "847"), ("false,2", "747")]),
    _visits("saved_slot_empty", _LIVE_SLOTS + _CHOOSE_SLOT + """  if on {*slot ??= &b}
  if y=*slot {y.n=7} else {b.n=8}
  p=none
 })
""", [("false,1", "47"), ("false,2", "847"), ("true,2", "747")]),
]
