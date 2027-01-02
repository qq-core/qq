"""Regression cases for temporary owners projected into iteration and slices."""

from . import ALL_RT_INTERP_PROFILES, Case, INTERP_ONLY_PROFILE


_SCALAR_OWNER = """mut trace=0
struct Owner: tag uint
Owner.close() uses state:
 trace=trace*10+tag
 tag=0
mark(tag uint) uint uses state:
 trace=trace*10+tag
 tag
make(tag uint) Owner uses state: Owner{mark(tag)}
index(stop bool) uint!missing uses state:
 _=mark(2)
 if stop: fail missing
 1
"""

_SCALAR_INPUTS = _SCALAR_OWNER + """produce(stop bool) Owner!missing uses state: make(index(stop)?+3)
local(n uint) Owner uses state:
 x=n+3
 make(x)
project(stop bool) uint!missing uses state: produce(stop)?.tag
take(a Owner,b uint) uint uses state: a.tag+b
sibling(stop bool) uint!missing uses state: take(make(1),project(stop)?)
main() int uses state:
 a=project(false) !missing: return 1
 if a!=4||trace!=244: return 2
 trace=0
 if local(2).tag!=5||trace!=55: return 3
 trace=0
 b=sibling(true) !missing: 9
 if b!=9||trace!=121: return 4
 trace=0
 c=sibling(false) !missing: return 5
 if c!=5||trace!=12441: return 6
 0
"""

_ARRAY = """mut log=0
struct Item: n uint, opt ?uint
Item.close() uses state:
 log=log*10+n
 n=0
 opt=none
Item.read(x uint) uint uses state:
 log=log*10+5
 n+x
make() Item[2]: [Item{1,7},Item{2,8}]
"""

_ARRAY_READS = _ARRAY + """next(b bool) uint!stop uses state:
 log=log*10+4
 if b: fail stop
 0
field(i uint) uint uses state: make()[i].n
optional(i uint) ?uint uses state: make()[i].opt
read(i uint) uint uses state: make()[i].read(7)
index_exit(b bool) uint!stop uses state: make()[next(b)?].n
arg_exit(b bool) uint!stop uses state: make()[next(false)?].read(next(b)?)
struct Grid: items Item[2][2]
grid() Grid: Grid{[[Item{1,7},Item{2,8}],[Item{3,9},Item{4,10}]]}
nested(i,j uint) uint uses state: grid().items[i][j].n
struct Box<T>: arr uint[2], rows uint[2][2], slots T[2]
Box<T>.close() uses state:
 log=log*10+8
 arr[1]=0
 rows[1][0]=0
 slots[1]=none
box() Box<?uint>:
 n uint
 n+=10
 Box<?uint>{[n,n+1],[[12,13],[14,15]],[none,16]}
at(stop bool) uint!stop uses state: box().rows[1][next(stop)?]
prepared(tag byte,stop bool) Item[2]!stop uses state:
 first=uint(tag)
 log=log*10+first
 if stop: fail stop
 n uint=first
 n++
 return [Item{first,7},Item{n,8}]
project(stop,skip bool) uint!stop uses state: (prepared(1,stop)?)[next(skip)?].n
main() int uses state:
 if field(0)!=1 || log!=21: return 1
 log=0
 if optional(0)!=7 || log!=21: return 2
 log=0
 if read(1)!=9 || log!=521: return 3
 log=0
 v=index_exit(true) catch { stop: 2 }
 if v!=2 || log!=421: return 4
 log=0
 w=arg_exit(true) catch { stop: 2 }
 if w!=2 || log!=4421: return 5
 log=0
 x=arg_exit(false) catch { stop: 2 }
 if x!=1 || log!=44521: return 6
 log=0
 if nested(1,0)!=3 || log!=4321: return 7
 log=0
 if box().arr[1]!=11 || log!=8: return 8
 log=0
 if box().slots[1]!=16 || log!=8: return 9
 log=0
 if box().arr?[2]!=none || log!=8: return 10
 log=0
 row=at(false) catch { stop: 0 }
 if row!=14 || log!=48: return 11
 log=0
 stopped=at(true) catch { stop: 17 }
 if stopped!=17 || log!=48: return 12
 log=0
 named=box()
 if named.arr[1]!=11 || log!=0: return 13
 built=project(false,false) catch { stop: 0 }
 if built!=1 || log!=1421: return 14
 log=0
 failed=project(true,false) catch { stop: 9 }
 if failed!=9 || log!=1: return 15
 log=0
 skipped=project(false,true) catch { stop: 9 }
 if skipped!=9 || log!=1421: return 16
 0
"""

_ARRAY_DEFER = """import std/vec
mut G=vec.new<uint>()
struct Item: n uint
Item.close() uses alloc state: G.push(n)
Item.read(k uint) uint: n+k
make() Item[2]: [Item{1},Item{2}]
index(b bool) uint!stop:
 if b: fail stop
 0
read_index(b bool) uint!stop uses alloc state:
 s=G[..]
 defer: _ = s[0]
 make()[index(b)?].n
read_argument(b bool) uint!stop uses alloc state:
 s=G[..]
 defer: _ = s[0]
 make()[0].read(index(b)?)
"""

_ARRAY_FALLIBLE = _ARRAY + """Item.try_value(ok bool) uint!stop:
 if !ok: fail stop
 n
Item.require(ok bool)!stop: ok else fail stop
run(i uint, ok bool) uint uses state: make()[i].try_value(ok) !stop: 9
recover(i uint, ok bool) uses state:
 make()[i].require(ok) !stop: log=log*10+5
main() int uses state:
 if run(0,true)!=1 || log!=21: return 1
 log=0
 if run(1,false)!=9 || log!=21: return 2
 log=0
 recover(0,true)
 if log!=21: return 3
 log=0
 recover(1,false)
 if log!=215: return 4
 0
"""

_ARRAY_TEXT = """import std/str
mut log=0
struct Item: b str.Buf, n uint
Item.close() uses alloc state:
 log=log*10+n
 b.close()
Item.view() str: b.as_str()
Item.default_view(k uint=0) str: if k==0: b.as_str() else: ""
make(n uint=1) Item[2] uses alloc: [Item{str.buf_from("a"),n},Item{str.buf_from("b"),2}]
accept(s str) bool: s=="a"
"""

_ARRAY_SYNC_VIEW = _ARRAY_TEXT + """left() str uses state:
 log=log*10+3
 "a"
mark(k uint) uint uses state:
 log=log*10+k
 1
after_close() str uses state: if log==21: "b" else: ""
main() int uses alloc state:
 if !accept(make()[0].view()) || log!=21: return 1
 log=0
 if left()!=make(mark(4))[0].b.as_str() || log!=3421: return 2
 log=0
 if !(make()[0].view() in "x","a") || log!=21: return 3
 log=0
 if !("a" in "a",make(mark(4))[0].b.as_str()) || log!=0: return 4
 if !("b" in "x",make()[1].view()) || log!=21: return 5
 log=0
 if "a"!=make()[0].default_view() || log!=21: return 6
 log=0
 if !("b" in make()[0].default_view(),after_close()) || log!=21: return 7
 log=0
 if !accept((make()[0] as Item).view()) || log!=21: return 8
 log=0
 if left()!=(make(mark(4))[0] as Item).b.as_str() || log!=3421: return 9
 0
"""

_ARRAY_TWO_VIEWS = """import std/str
mut log=0
struct Item: b str.Buf, close_mark uint
Item.close() uses alloc state:
 log=log*10+close_mark
 b.close()
Item.view() str uses state:
 log=log*10+3
 b.as_str()
make(close_mark uint) Item[1] uses alloc: [Item{str.buf_from("a"),close_mark}]
mark(event,close_mark uint) uint uses state:
 log=log*10+event
 close_mark
next(stop bool) uint!absent uses state:
 log=log*10+4
 if stop: fail absent
 0
accept(a,b str) bool uses state:
 log=log*10+5
 a==b
call(stop bool) bool!absent uses alloc state: accept(make(mark(1,7))[0].view(),make(mark(2,8))[next(stop)?].view())
compare(stop bool) bool!absent uses alloc state: make(mark(1,7))[0].view()==make(mark(2,8))[next(stop)?].view()
main() int uses alloc state:
 ok=call(false) catch { absent: false }
 if !ok || log!=13243587: return 1
 log=0
 exited=call(true) catch { absent: false }
 if exited || log!=132487: return 2
 log=0
 equal=compare(false) catch { absent: false }
 if !equal || log!=1324387: return 3
 log=0
 stopped=compare(true) catch { absent: false }
 if stopped || log!=132487: return 4
 0
"""

_ARRAY_COMPARE_SAVED_LEFT = """import std/str
struct Item: data byte[600000000], b str.Buf
Item.close() uses alloc: b.close()
Item.view() str: b.as_str()
make() Item[1]: [Item{}]
check() bool uses alloc:
 pad byte[473741792]
 _=pad[0]
 "x"==make()[0].view()
main() int uses alloc:
 if check(): 0 else: 1
"""

_ARRAY_VIEW_CLOSE = _ARRAY_TEXT + """call() uses alloc state:
 p=&log
 _=accept(make()[0].view())
 _=*p
comparison() uses alloc state:
 p=&log
 _="a"==make()[0].b.as_str()
 _=*p
member() uses alloc state:
 p=&log
 _=("a" in "x",make()[0].b.as_str())
 _=*p
comparison_default() uses alloc state:
 p=&log
 _="a"==make()[0].default_view()
 _=*p
member_default() uses alloc state:
 p=&log
 _=("a" in "x",make()[0].default_view())
 _=*p
"""

_ARRAY_VIEW_ESCAPE = _ARRAY_TEXT + """stored() uses alloc:
 v=make()[0].b.as_str()
 _=v[0]
returned() str uses alloc: make()[0].view()
"""

_ROWS = """mut trace=0
struct Row: tag uint, text str, cells byte[2]
Row.close() uses state:
 trace=trace*10+tag
 text=""
make(n uint) Row: Row{n,"abc",[1,2]}
rows() Row[2]: [make(1),make(2)]
"""

_LENGTHS = _ROWS + """direct() uint uses state: make(3).text.len
choose(b bool) uint uses state:
 return (if b: make(4) else: make(5)).text.len
next(ok bool) uint!stop uses state:
 trace=trace*10+7
 ok else stop
 1
width(ok bool) uint!stop uses state: rows()[0:2][next(ok)?].text[0:3].len
read() uses state:
 keep=make(6)
 assert(direct()==3 && trace==3)
 assert(choose(false)==3 && trace==35)
 assert(keep.text.len==3 && trace==35)
 assert(rows()[0:1][0].cells.len==2 && trace==3521)
 assert(rows()[0:1][0].text[0:2].len==2 && trace==352121)
 n=width(true) !stop: 0
 assert(n==3 && trace==352121721)
 _=width(false) !stop: assert(trace==352121721721)
 assert(keep.text.len==3)
main() uses state:
 read()
 assert(trace==3521217217216)
"""

_FRAME_READS = (
    ("uint", "make().text.len"),
    ("byte", "make().cells[0]"),
    ("byte", "rows()[0].cells[0]"),
    ("byte", "rows()[0:1][0].text[0]"),
    ("uint", "rows()[0:1][0].text[0:0].len"),
)


def _field_frame(extra):
    # One scoped Row and the explicit pad must fit in 1 GiB together.
    pad = (1 << 30) - 600000016 + extra
    return """struct Row: cells byte[600000000], text str
Row.close(): text=""
make() Row: Row{}
rows() Row[1]: [Row{}]
""" + "".join(f"read{i}() {ty}:\n pad byte[{pad}]\n _=pad[0]\n {expr}\n" for i, (ty, expr) in enumerate(_FRAME_READS))


_CAST_OWNER = """import std/str
mut trace=0
struct Text: data str.Buf
Text.close() uses alloc state:
 trace=trace*10+3
 data.close()
text() Text uses alloc: Text{str.buf_from("ab")}
"""

_VIEW_INDEX = _CAST_OWNER + """index(stop bool) uint!missing uses state:
 trace=trace*10+2
 if stop: fail missing
 1
"""

_CAST_INPUTS = _VIEW_INDEX + """pick(s str,i uint) byte uses state:
 trace=trace*10+6
 s[i]
read(stop bool) byte!missing uses alloc state:
 pick(text().data as str,index(stop)?)
main() int uses alloc state:
 ch=read(false) !missing: return 1
 if ch!='b'||trace!=263: return 2
 trace=0
 _=read(true) !missing: 'a'
 if trace!=23: return 3
 trace=0
 if str(text().data).len!=2||trace!=3: return 4
 trace=0
 _=text().data as const []byte
 if trace!=3: return 5
 0
"""


CASES = [
    Case("owner_getter_reads", "temporal", "run", "pass", _VIEW_INDEX + """read(stop bool) byte!missing uses alloc state:
 text().data.as_str()[index(stop)?]
main() uses alloc state:
 keep=text()
 assert(text().data.as_str().len==2 && trace==3)
 assert(keep.data.as_str()[0]=='a' && trace==3)
 ch=read(false) !missing: 'x'
 assert(ch=='b' && trace==323)
 _=read(true) !missing: 'x'
 assert(trace==32323)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("owner_getter_effect", "temporal", "check", "err:E105",
         _CAST_OWNER + "width() uint uses alloc: text().data.as_str().len\n", selfhost_strict=True),
    Case("owner_getter_element", "temporal", "run", "pass", """import std/vec
mut trace=0
struct Leaf: n uint
Leaf.close() uses state:
 trace=trace*10+n
 n=0
leaves() vec.Vec<Leaf> uses alloc:
 v=vec.new<Leaf>()
 v.push(Leaf{3})
 v
main() uses alloc state:
 assert(leaves().as_const_slice().len==1 && trace==3)
 assert(leaves().as_slice()[0].n==3 && trace==33)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("owner_view_cast_escape", "temporal", "check", "err:E122", """import std/vec
import std/str
read() uint uses alloc:
 v=vec.from([1,2]) as const []uint
 s=str(str.buf_from("abc"))
 opt=str.buf_from("abc") as ?str
 v.len+s.len+(opt??"").len
""", must_contain=(" view ", " temporary ", ".qq:4:", ".qq:5:", ".qq:6:"), min_count=3, selfhost_strict=True),
    Case("owner_view_cast_cleanup", "temporal", "run", "pass", _CAST_INPUTS,
         profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("owner_view_cast_present", "temporal", "run", "pass", _CAST_OWNER + """size(s ?str) ?uint: s?.len
read() ?uint uses alloc state:
 _=(text().data as ?str)?
 if trace!=33: return 0
 trace=0
 ((text().data as str) as ?str)?.len
other() str uses state:
 trace=9
 "x"
main() int uses alloc state:
 if (size(text().data as ?str)??0)!=2||trace!=3: return 1
 if (read()??0)!=2||trace!=3: return 2
 trace=0
 if ((text().data as ?str)??other()).len!=2||trace!=3: return 3
 trace=0
 _=text().data as ?const []byte
 _=(text().data as ?str)??other()
 if trace!=33: return 4
 trace=0
 if (text().data as ?str)!=(text().data as ?str)||trace!=33: return 5
 0
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("owner_view_cast_effect", "temporal", "check", "err:E105",
         _CAST_OWNER + "size() uint uses alloc: (text().data as str).len\n", selfhost_strict=True),
    Case(
        "for_method_temp_owner_f134",
        "temporal",
        "run",
        "pass",
        '''import std/str
mut closed=0
struct TextOwner: text str.Buf
TextOwner.close() uses alloc state:
 closed++
 text.close()
TextOwner.view() str: text.as_str()
make_text() TextOwner uses alloc: TextOwner{str.buf_from("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")}
main() int uses alloc state:
 sum=0
 for ch in make_text().view(): sum+=ch as uint
 if sum==40*65 && closed==1: 0 else: 1
''',
        profiles=INTERP_ONLY_PROFILE,
        selfhost_strict=True,
    ),
    Case("projection_field_length", "temporal", "run", "pass", _LENGTHS,
         profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("projection_field_length_effect", "temporal", "check", "err:E105",
         _ROWS + "width() uint: rows()[0:1][0].text[0:2].len\n", selfhost_strict=True),
    Case("projection_field_length_frame", "temporal", "check", "err:E117", _field_frame(1),
         min_count=len(_FRAME_READS), selfhost_strict=True),
    Case("projection_field_length_frame_limit", "temporal", "check", "pass", _field_frame(0), selfhost_strict=True),
    Case("indexed_argument_owner", "temporal", "run", "pass", """import std/vec
import std/str
numbers() vec.Vec<uint> uses alloc: vec.from([7,8])
letters() str.Buf uses alloc: str.buf_from("ABCD")
total(p const *uint,b const *byte) uint: *p+(*b as uint)
position(stop bool) uint!missing:
 if stop: fail missing
 1
pick(index_stop,later_stop bool) uint!missing uses alloc:
 total(&numbers()[position(index_stop)?],&letters()[position(later_stop)?])
add(n uint,b const *byte) uint: n+(*b as uint)
choose(stop bool) uint uses alloc:
 add(b=&letters()[0] n=if stop: return 2 else: 7)
main() int uses alloc:
 n=pick(false,false) !missing: return 1
 if n!=74: return 2
 first=pick(true,false) !missing: 3
 if first!=3: return 3
 later=pick(false,true) !missing: 4
 if later!=4: return 4
 if choose(true)!=2||choose(false)!=72: return 5
 v=numbers()
 b=letters()
 if total(&v[0],&b[0])!=72: return 6
 if v[1]!=8||b[1]!='B': return 7
 0
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("array_projection_cleanup", "temporal", "run", "pass", _ARRAY_READS,
         profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("array_projection_cleanup_no_warning", "temporal", "check", "pass", _ARRAY_READS,
         check_flags=("--warn-leaks",), must_not_contain_re=r"\bE131\b", selfhost_strict=True),
    Case("array_projection_fallible_call", "temporal", "run", "pass", _ARRAY_FALLIBLE,
         profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("array_projection_sync_view", "temporal", "run", "pass", _ARRAY_SYNC_VIEW,
         profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("scalar_constructor_inputs_success", "temporal", "run", "pass", _SCALAR_INPUTS,
         profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("scalar_constructor_inputs_layout", "temporal", "check", "err:E105", _SCALAR_OWNER + """mk(n uint) Owner: Owner{n}
build(n uint) Owner:
 x=n*alignof(Owner)
 mk(x+sizeof(Owner))
probe(n uint) uint: build(n).tag
""", must_contain=("implicit cleanup calling 'Owner.close' requires state",), selfhost_strict=True),
    Case("scalar_constructor_inputs_early_return", "temporal", "check", "warn:E131", _SCALAR_OWNER + """select(x,y uint) uint: x+y
produce(src *Owner,ok bool) Owner!missing uses state:
 make(select(index(false)?,if ok: 1 else: return trust {load(src)}))
probe(src *Owner) uint!missing uses state: produce(src,false)?.tag
""", check_flags=("--warn-leaks",), selfhost_strict=True),
    Case("array_projection_two_views", "temporal", "run", "pass", _ARRAY_TWO_VIEWS,
         profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("array_projection_compare_saved_left_frame", "temporal", "check", "err:E117", _ARRAY_COMPARE_SAVED_LEFT,
         selfhost_strict=True),
    Case("array_projection_compare_at_frame_limit", "temporal", "check", "pass",
         _ARRAY_COMPARE_SAVED_LEFT.replace("473741792", "473741784"), selfhost_strict=True),
    Case("array_projection_view_close", "temporal", "check", "err:E130", _ARRAY_VIEW_CLOSE,
         must_contain=("borrow invalidated here",), must_not_contain_re=r"(?s)(?:error\[E130\].*?){6}",
         min_count=5, selfhost_strict=True),
    Case("array_projection_view_escape", "temporal", "check", "err:E122", _ARRAY_VIEW_ESCAPE,
         must_contain=("view of a temporary owner",), min_count=2, selfhost_strict=True),
    Case("array_projection_deferred_read", "temporal", "check", "err:E130", _ARRAY_DEFER,
         must_contain=("borrow invalidated here",), min_count=2, selfhost_strict=True),
    Case("array_projection_close_effect", "temporal", "check", "err:E105", _ARRAY + """
read(i uint) uint: make()[i].n
setup() Item[2]:
 n=2
 [Item{1,7},Item{n,8}]
project(i uint) uint: setup()[i].n
""", must_contain=("implicit cleanup of 'Item[2]' requires state",), min_count=2, selfhost_strict=True),
]
