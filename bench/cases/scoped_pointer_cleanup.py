"""A first write must select a single cleanup, even through a pointer slot or a callback."""
from .implicit import _check, _run


def _reject(name, code):
    return _check(name, code, "err:E123", must_contain=("ambiguous first write",))


def _redirect(name, body, helpers=""):
    return _run(name, helpers + f"""fill(run bool) uses state panic:
 x Leaf
 y Leaf
{body}
main() uses state panic:
 fill(false)
 assert(count==0)
 fill(true)
 assert(count==1&&trace==7)
""")


_GLOBALS = """mut first=Leaf{2}
mut second=Leaf{3}
struct Pair: left,right *Leaf
external() Pair uses state: Pair{&first,&second}
get() *Leaf uses state: &first
write(p *Leaf): p.n=7
fill(on bool) uses state:
 x Leaf
 y Leaf
"""

_GETTER = """struct Link: p *Leaf
struct Box: rows Link[1],other *Leaf
mut ticks=0
tick() uint uses state { ticks++; 0 }
"""

_INVOKE = "invoke(f Fn() uses panic,run bool) uses panic: if run: f()\n"


CASES = [
    _reject("parameter_nested_join", """struct Holder: p *Leaf
struct Wrapper: h *Holder
fill(w Wrapper,on bool) uses state:
 x Leaf
 h=w.h
 p=h.p
 if on: p=&x
 p.n=7
"""),
    _check("parameter_pointer_alias", """struct Holder: p *Leaf
both(a,b *Leaf) { a.n=7; b.n=8 }
fill(h Holder) uses state:
 x Leaf
 l=h.p
 r=h.p
 both(l,r)
""", "err:E132", must_contain=("cannot borrow 'h' as mutable",)),
    _check("parameter_slot_cleanup", """struct Rows: slots [1]*Leaf
fill(rows Rows) uses state panic:
 x Leaf
 rows.slots[0].close()
""", "err:E123", must_contain=("cannot determine the owner",)),
    _check("parameter_padded_replacement", """struct Wide: pad byte[512],names str[128],p *Leaf
fill(h Wide) uses state:
 x Leaf
 h.p=&x
 h.p.n=7
""", "pass"),
    _redirect("scalar_address_store", """ p=&x.n
 slot=&p
 *slot=&y.n
 if run: **slot=7"""),
    _redirect("scalar_address_setter", """ p=&x.n
 slot=&p
 set(slot,&y.n)
 if run: **slot=7""", "set(slot **uint,q *uint): *slot=q\n"),
    _redirect("scalar_field_store", """ h=Holder{1,&x.n}
 slot=&h.p
 *slot=&y.n
 if run: **slot=7""", "struct Holder: tag uint,p *uint\n"),
    _redirect("scalar_array_capture", """ z Leaf
 a=[&x.n,&z.n]
 a[1]=&y.n
 invoke(|| {*a[1]=7},run)""", _INVOKE),
    _redirect("scalar_slot_capture", """ p=&x.n
 slot=&p
 invoke(|| {**slot=7},run)""", _INVOKE),
    _redirect("scalar_nested_slot", """ p=&x.n
 box=Box{&p}
 invoke(|| {**box.slot=7},run)""", _INVOKE + "struct Box: slot **uint\n"),
    _reject("scalar_captured_join", """invoke(f Fn()): f()
fill(other **uint,on bool) uses state:
 x Leaf
 p=&x.n
 slot=if on: &p else: other
 invoke(|| {**slot=7})
"""),
    _reject("scalar_array_choice", """fill(i uint) uses state panic:
 x Leaf
 y Leaf
 a=[&x.n,&y.n]
 *a[i]=7
"""),
    _reject("scalar_address_join", """fill(on bool) uses state:
 x Leaf
 y Leaf
 p=&x.n
 slot=&p
 if on: *slot=&y.n
 **slot=7
"""),
    _reject("global_pair_choice", _GLOBALS + " write((if on: Pair{&x,&y} else: external()).left)\n"),
    _reject("opaque_address_join", _GLOBALS + """ make=get
 p=&x
 if on: p=make()
 write(p)
"""),
    _reject("opaque_record_join", _GLOBALS + """ make=external
 pair=Pair{&x,&y}
 if on: pair=make()
 write(pair.right)
"""),
    _run("opaque_address_sibling", _GLOBALS + """ make=get
 pair=Pair{&x,&y}
 if on: pair.left=make()
 write(pair.right)
main() uses state:
 fill(true)
 fill(false)
 assert(count==2&&trace==77)
"""),
    _reject("getter_missing_field", """struct Link: p *Leaf
read(l *Link) *Leaf: l.p
fill(other *Link,on bool) uses state:
 x Leaf
 a=Link{&x}
 p=if on: &a else: other
 read(p).n=7
"""),
    _reject("getter_effectful_index", _GETTER + """pick(b *Box) *Leaf uses panic state: b.rows[tick()].p
fill() uses state panic:
 x Leaf
 y Leaf
 b=Box{[Link{&x}],&y}
 pick(&b).n=7
"""),
    _run("getter_pure_index", _GETTER + """pick(b *Box,i uint) *Leaf uses panic: b.rows[i+0].p
fill(i uint) uses state panic:
 x Leaf
 y Leaf
 b=Box{[Link{&x}],&y}
 pick(&b,i).n=7
main() uses state panic:
 fill(0)
 assert(count==1&&trace==7)
"""),
]
