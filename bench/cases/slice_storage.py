"""Stored slice aliases and owning-array fixtures."""

from . import ALL_RT_INTERP_PROFILES, Case
from .destruction import _TRACE

_WRITE = "write(x,y bytes): x[0]=y[0]\n"
_TAKE = "take(p *byte,y bytes): *p=y[0]\n"
_PAIR = "pair(p,q *byte): *p=*q\n"
_ARRAY = "run(m uint):\n a byte[4]=[1,2,3,4]\n "


def _check(name, program, expected="err:E132"):
    return Case("slice_" + name, "temporal", "check", expected, program + "\n", selfhost_strict=True)


CASES = [
    Case("slice_vector_descriptor", "temporal", "run", "pass", """import std/vec
import std/sort
bump(s []uint): s[0]+=1
first(rows *vec.Vec<vec.Vec<uint>>,i uint) uint:
 row=rows.ref_mut(i)
 sort.slice_u64(row.as_slice())
 values=row.as_slice()
 bump(values)
 row.get(0)
main() uses alloc:
 use rows=vec.new<vec.Vec<uint>>()
 rows.push(vec.from<uint>([9,2]))
 assert(first(&rows,0)==3)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    _check("array_tail", """pick(a Vec<uint>[2],p bool) Vec<uint>[2] uses alloc:
 out=if p {v=a;v} else {trust {v=a;v}}
 return out
get(a Vec<uint>[2],p bool) Vec<uint>[2]!bad uses alloc {p else bad;a}
choose(a,b Vec<uint>[2],p bool) Vec<uint>[2] uses alloc:
 out=get(a,p) !bad {v=b;v}
 return out""", "pass"),
    _check("stored_string", """write(x bytes,v str): x[0]=v[0]
run(rows []str,x bytes):
 v=rows[..]
 rows[0]=x as str
 write(x,v[0])"""),
    _check("stored_rebind", """write(x bytes,v str): x[0]=v[0]
run(s,t []str,x bytes):
 v=s
 s=t
 s[0]=x as str
 write(x,v[0])""", "pass"),
    _check("stored_buffer", _WRITE + "run(a []bytes,s bytes):\n v=a\n v[0]=s\n write(a[0],s)"),
    _check("stored_call", """remember(x []str,y bytes): x[0]=y as str
write(x bytes,v str): x[0]=v[0]
run(s []str,x bytes):
 v=s
 remember(s[..],x)
 write(x,v[0])"""),
    _check("stored_choice", """remember(x []str,y bytes): x[0]=y as str
write(x bytes,v str): x[0]=v[0]
run(s,t []str,x bytes,b bool):
 remember(if b: s else: t,x)
 write(x,s[0])"""),
    _check("stored_escape", """remember(x []str,y bytes): x[0]=y as str
run(s []str):
 a byte[4]
 remember(s[..],a[..])""", "err:E122"),
    _check("stored_field", """struct R: text str
write(x bytes,v str): x[0]=v[0]
run(s []R,x bytes):
 v=s
 s[..][0].text=x as str
 write(x,v[0].text)"""),
    _check("copied_field", """struct R: text str
write(x bytes,v str): x[0]=v[0]
run(s []R,x bytes):
 v=s[0]
 s[0].text=x as str
 write(x,v.text)""", "pass"),
    _check("element_copy", """import std/vec
run(args []str) uses alloc mem:
 v=vec.new<str>()
 for a in args: v.push(a)""", "pass"),
    _check("address_parameter", _TAKE + "run(s bytes,i uint):\n v=s\n take(&v[i],s)"),
    _check("address_offset", _PAIR + "run(s bytes):\n v=s[1..]\n pair(&s[1],&v[0])"),
    _check("address_split", _PAIR + "run(s bytes):\n v=s[1..]\n pair(&v[0],&v[1])", "pass"),
    _check("address_array", _TAKE + _ARRAY + "v bytes=a\n take(&v[0],a)"),
    _check("address_field", _PAIR + "struct H: v bytes\nrun(h H): pair(&h.v[0],&h.v[0])"),
    _check("address_scalar", _TAKE + "run(s bytes):\n v=s\n b=v[0]\n take(&b,s)", "pass"),
    _check("resliced", _WRITE + "run(a bytes): write(a[..][..2],a[..2])"),
    _check("read_write", "mix(x str,y bytes): y[0]=x[0]\n" + _ARRAY + "mix(a,a)"),
    _check("reads", "read(x,y str): _=x.len+y.len\n" + _ARRAY + "read(a,a)", "pass"),
    _check("retained", "keep(x,y bytes) bytes: x\n" + _ARRAY + "_=keep(a[..2],a[2..])"),
    _check("non_scalar", """struct Row: v uint
pair(x,y []Row): x[0]=y[0]
run():
 a Row[4]
 pair(a[..2],a[2..])"""),
    _check("third_argument", """touch(x bytes) uint { x[0]=4; 1 }
three(x,y bytes,n uint): x[0]=y[n]
run():
 a byte[4]
 three(a[..2],a[2..],touch(a))"""),
    _check("nested_mutation", """touch(x bytes) uint { x[0]=4; 1 }
set(x bytes,n uint): x[0]=n as byte
run():
 a byte[4]
 set(a,touch(a))"""),
    *[
        _check(name, "pick(x bytes) bytes: x\n" + _ARRAY + bind + "\n a[0]=7\n _=v[0]", "err:E130")
        for name, bind in (
            ("stale", "v bytes=a"),
            ("stale_explicit", "v=a[..]"),
            ("stale_rebound", "b=a\n v bytes=b\n v=a"),
            ("stale_returned", "v=pick(a)"),
        )
    ],
    _check("words", """write(x,y []uint): x[0]=y[0]
run():
 a=[1,2,3,4]
 v []uint=a
 write(a,v)"""),
]

# A slice argument borrows the elements even when the fixed array owns them.
_LEAF = "struct Leaf: n uint\nLeaf.close(): _=n\n"
_OWNERS = _LEAF + """struct Batch: owned Leaf[2], view const []Leaf
read(rows const []Leaf) uint: rows[0].n
dot(a,b const []Leaf) uint: a[0].n*b[0].n+a[1].n*b[1].n
tail(rows const []Leaf) const []Leaf: rows[1..]
take(rows Leaf[2]) uint: rows[0].n
mix(view const []Leaf,moved Leaf[2]) uint: view[0].n+moved[0].n
copy(dst []Leaf,src const []Leaf): dst[0].n=src[0].n
run(cb fn(const []Leaf) uint) uint:
 a=[Leaf{2},Leaf{5}]
 """
_BATCH = "b=[Leaf{3},Leaf{4}]\n r=Batch{view=a owned=b}\n "

# Spell out both forms for a simultaneous move and for a returned subslice.
CASES += [
    _check("owner_" + name, _OWNERS + body, expected)
    for name, body, expected in (
        ("local_array", "v const []Leaf=a\n _=read(v)\n dot(a,a)+a[0].n", "pass"),
        ("known_array", "f=read\n _=f(a)\n take(a)", "pass"),
        ("unknown_array", "_=cb(a)\n a[0].n", "err:E122"),
        ("record_array", _BATCH + "r.view[1].n+r.owned[0].n+a[0].n", "pass"),
        ("moved_field_array", _BATCH + "b[0].n", "err:E123"),
        ("mixed_fields_array", "r=Batch{view=a owned=a}\n r.view[0].n", "err:E132"),
        ("mixed_fields_slice", "r=Batch{view=a[..] owned=a}\n r.view[0].n", "err:E132"),
        ("overlap_array", "copy(a,a)\n a[0].n", "err:E132"),
        ("mixed_array", "mix(a,a)", "err:E132"),
        ("mixed_local_array", "v const []Leaf=a\n mix(v,a)", "err:E132"),
        ("stale_local_array", "v const []Leaf=a\n _=take(a)\n v[0].n", "err:E130"),
        ("stale_return_array", "f=tail\n v=f(a)\n _=take(a)\n v[0].n", "err:E130"),
        ("stale_field_array", _BATCH + "_=take(a)\n r.view[0].n", "err:E130"),
        ("mixed_slice", "mix(a[..],a)", "err:E132"),
        ("stale_return_slice", "f=tail\n v=f(a[..])\n _=take(a)\n v[0].n", "err:E130"),
        ("move", "_=take(a)\n a[0].n", "err:E123"),
    )
]
CASES += [
    _check("owner_inline_record", _LEAF + """struct View: items const []Leaf
mix(view View,moved Leaf[2]) uint: view.items[0].n+moved[0].n
run() uint:
 a=[Leaf{2},Leaf{5}]
 mix(View{a},a)"""),
    # An implicit drop only visits the owning array. A custom hook can still read the view.
    Case("slice_owner_sibling_cleanup", "temporal", "run", "pass", _TRACE + """struct Batch: owned Leaf[2], view const []Leaf
take(a Leaf[2]) uses state: _=a[0].n
run() uses state:
 a=[Leaf{1},Leaf{2}]
 r=Batch{owned=[Leaf{3},Leaf{4}] view=a}
 take(a)
 assert(trace==21 && r.owned[0].n==3)
main() uses state:
 run()
 assert(trace==2143 && count==4)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    *[_check("owner_nested_" + name, _OWNERS + """r=Wrap{Batch{owned=[Leaf{3},Leaf{4}] view=a}}
 take(a)
struct Wrap: part Batch
""" + hook, expected) for name, hook, expected in (
        ("cleanup", "", "pass"),
        ("hook", "Batch.close() { _=view[0].n; drop_val(&owned) }", "err:E130"),
    )],
    Case("slice_owner_cleanup", "temporal", "run", "pass",
         _TRACE + """read(a const []Leaf,n uint) uint: a[0].n+a[1].n+n
bump(a []Leaf,n uint): a[0].n+=n
later(stop,n uint) uint!bad uses state:
 assert(count==0)
 stop!=n else bad
 n
trial(sliced bool,stop uint)!bad uses state:
 a=[Leaf{1},Leaf{2}]
 v=if sliced: read(a[..],later(stop,1)?) else: read(a,later(stop,1)?)
 assert(v==4&&a[0].n==1&&count==0)
 if sliced: bump(a[..],later(stop,2)?)
 else: bump(a,later(stop,2)?)
 assert(a[0].n==3&&a[1].n==2&&count==0)
main() uses state:
 for sliced in [false,true]:
  for stop..3:
   trace=0; count=0
   failed=false
   trial(sliced,stop) !bad: failed=true
   assert(failed==(stop!=0)&&count==2)
   assert(trace==(if failed: 21 else: 23))
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
]
