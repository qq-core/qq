"""Mutable argument overlap and implicit array-to-slice conversions."""

from . import ALL_RT_INTERP_PROFILES, Case, slice_storage
from .slice_storage import _ARRAY, _WRITE, _check


_OWNED_ELEMENT_ARGS = """import std/str
import std/vec
struct Row: left,right str.Buf
append(text str,out *str.Buf) uses alloc: out.push(text)
choose() bool: true
main() uses alloc:
 rows=vec.new<Row>()
 rows.push(Row{str.buf_from("a"),str.buf_from("b")})
 row=rows.ref_mut(0)
 """


CASES = [
    Case("slice_try_bound", "temporal", "run", "pass", """edge(ok bool) uint!bad { ok else bad; 1 }
part(s str,ok bool) uint!bad:
 a=s[edge(ok)?..3]
 b=s[edge(ok)?..]
 assert(a=="bc" && b=="bcd")
 n=0
 for i in edge(ok)?..3: n+=i
 for i in edge(ok)?..=3: n+=i
 n
main():
 assert((part("abcd",true) !bad: 0)==9)
 assert((part("abcd",false) !bad: 0)==0)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    _check("try_bool_bound", "edge() bool!bad: true\npart(s str) str!bad: s[edge()?..]", "err:E116"),
    Case("slice_unpack_array_view", "temporal", "check", "err:E116", """pick() (byte[3],uint) { a byte[3]; (a,3) }
f():
 s str=""
 s,n=pick()
 opt ?str=none
 opt,_=pick()
 p=pick()
 b bytes=[]
 b,_=p
 v const []uint=[]
 a uint[2]
 _,v=(n,a)
""", min_count=4, must_contain=("bind the array first",), selfhost_strict=True),
    Case("slice_unpack_array_bind", "temporal", "run", "pass", """pick() (byte[3],uint) { a byte[3]=[65,66,67]; (a,3) }
main():
 data,n=pick()
 s str=data
 assert(s=="ABC"&&n==3)
 _,n=pick()
 s,_=(data[..],n)
 assert(s=="ABC")
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case(
        "slice_const_views", "temporal", "run", "pass",
        """const DATA uint[_]=[2,5,9]
sum(s const []uint) uint:
 n=0
 for x in s: n+=x
 n
both(a,b const []uint) uint: a[0]+b[1]
head<T>(s const []T) T: s[0]
tail(s const []uint) const []uint: s[1..]
main():
 a=[1,2,3]
 m []uint=a
 v const []uint=m
 assert(sum(v)==6&&sum(m)==6)
 assert(sum(DATA)==16&&sum(DATA[1..])==14)
 assert(both(v,v)==3&&both(a,a)==3)
 assert(head(a)==1&&head(m)==1&&head(v)==1)
 p=&v[1]
 assert(*p==2)
 v=tail(v)
 assert(v[0]==2&&v.len==2)
 v=DATA
 assert(v[2]==9)
 w=DATA[1..]
 assert(w[0]==5)
 empty uint[0]
 assert(sum(empty)==0)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "slice_const_bytes", "temporal", "run", "pass",
        """const DATA byte[_]=[65,66,67]
text(s const []byte) str: s
first<T>(s const []T) T: s[0]
main():
 a byte[3]=[65,66,67]
 b bytes=a
 v const []byte="abcd"
 assert(text(v[1..])=="bcd"&&text("abcd")=="abcd")
 assert(text(b)=="ABC"&&text(DATA)=="ABC")
 assert(text(DATA[1..])=="BC"&&first("qq")=='q')
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "slice_const_callback", "temporal", "run", "pass",
        """head(a const []uint) uint: a[0]
read(a const []byte) str: a
tail(a const []uint) const []uint: a[1..]
first(a const []const *uint) uint: *a[0]
apply(f fn([]uint) uint) uint:
 a=[5,9]
 f(a)
main():
 assert(apply(head)==5&&apply(|s const []uint| s[1])==9)
 f fn(bytes) str=read
 b byte[2]=[81,81]
 assert(f(b)=="QQ")
 sub fn([]uint) const []uint=tail
 a=[1,2,3]
 t=sub(a)
 assert(t[0]==2&&t.len==2)
 get fn([]const *uint) uint=first
 v=7
 p const *uint=&v
 refs=[p]
 assert(get(refs)==7)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    _check("const_callback_reverse", "g(a []uint): a[0]=0\nf():\n p fn(const []uint)=g", "err:E116"),
    _check("const_callback_result", "g(a const []uint) byte: 0\nf():\n p fn([]uint) uint=g", "err:E116"),
    _check("const_callback_element", "g(a const []const *uint): _=a.len\nf():\n p fn([]*uint)=g", "err:E116"),
    _check("const_callback_effect", 'g(a const []uint) uses io: puts("ok")\nf():\n p fn([]uint)=g', "err:E105"),
    _check("const_callback_local", "g(a const []byte) str: a\nf() str:\n p fn(bytes) str=g\n a byte[1]\n p(a)", "err:E122"),
    _check("const_callback_retain", """struct Slot: text str
keep(d *Slot,s const []byte): d.text=s
peek(d *Slot,s bytes): _=s.len
f(flag bool) uint uses alloc:
 slot=Slot{"x"}
 b=str.buf_new()
 b.push("one")
 p fn(*Slot,bytes)=peek
 if flag: p=keep
 p(&slot,b[..])
 b.push("two")
 slot.text.len""", "err:E130"),
    Case(
        "slice_const_choice", "temporal", "run", "pass",
        """choose(s const []uint,ok bool) ?const []uint:
 if ok: return s
 none
sel(a,b const []uint,c bool) const []uint: if c: a else: b
main():
 a=[2,3]
 b=[4,5]
 x []uint=a
 y const []uint=b
 p=if true: x else: y
 q=if true: y else: x
 assert(sel(p,q,true)[0]==2&&sel(p,q,false)[1]==5)
 if v=choose(x,true): assert(v[1]==3)
 else: assert(false)
 assert(choose(a,false)==none)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "slice_const_reflection", "temporal", "run", "pass",
        """kind<T>() str: T.kind
name<T>() str: T.name
main():
 assert(kind<const []uint>()=="slice")
 assert(name<[]uint>()=="[]uint")
 assert(name<const []uint>()=="const []uint")
 assert(name<?const []uint>()=="?const []uint")
 assert(name<const []const *byte>()=="const []const *byte")
 assert(name<[]const []uint>()=="[]const []uint")
 assert(name<[3][]byte>()=="[3][]byte")
 assert(name<[]byte[3]>()=="[]byte[3]")
 assert(name<[2][3]const []uint>()=="[2][3]const []uint")
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case("slice_const_storage", "temporal", "run", "pass", """import std/vec
import std/str
struct Row: name str, fields vec.Vec<str>
struct Input: row Row, text str.Buf, counts []uint
Input.label() str: row.name
copy(h const *Input) Row uses alloc:
 names=h.row.fields[1..]
 text=h.text[..]
 counts=h.counts[..]
 assert(names[0]=="b" && text[0]=='a' && counts[0]==2)
 Row{h.label(),vec.from<str>(h.row.fields[..])}
main() uses alloc:
 ns=[2]
 h=Input{Row{"name",vec.from<str>(["a","b"])},str.repeat("a",2),ns[..]}
 r=copy(&h)
 assert(r.name=="name" && r.fields[1]=="b")
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("slice_zero_sized_cell", "temporal", "check", "err:E123", """import std/vec
import std/cell
struct Z {}
f(v *vec.Vec<cell.Cell<Z>>,s const []cell.Cell<Z>) uses alloc: v.extend_slice(s)
""", selfhost_strict=True, expected_file="std/vec.qq"),
    Case("slice_const_storage_write", "temporal", "check", "err:E114", """import std/vec
struct Row: names vec.Vec<str>, counts []uint
edit(h const *Row):
 names=h.names[..]
 counts=h.counts[..]
 names[0]="a"
 counts[0]++
""", min_count=2, must_contain=("cannot mutate through",), selfhost_strict=True),
    Case("slice_copied_alias", "temporal", "check", "err:E132", """import std/vec
struct Row: key const *uint, fields vec.Vec<*uint>
Row.first() const *uint: key
copy(h *Row) Row uses alloc: Row{h.first(),vec.from<*uint>(h.fields[..])}
struct Words: key str, fields vec.Vec<str>
Words.edit() str { fields[0]="new"; key }
update(h *Words) Words uses alloc: Words{h.edit(),vec.from<str>(h.fields[..])}
""", min_count=2, selfhost_strict=True),
    Case(
        "slice_const_ranges", "temporal", "check", "err:E114",
        "const DATA uint[_]=[2,5,9]\nf():\n a []uint=DATA[..1]; b []uint=DATA[1..]\n",
        min_count=2, must_not_contain_re=r"(?s)E114.*E114.*E114", selfhost_strict=True,
    ),
    Case(
        "slice_const_writes", "temporal", "check", "err:E114",
        "f(a const []uint):\n a[0]++\n a[1]=4\n",
        min_count=2, must_not_contain_re=r"(?s)E114.*E114.*E114", selfhost_strict=True,
    ),
    *[
        _check("const_" + name, code, "err:E114")
        for name, code in (
            ("field", "struct Pt: x uint\nf(a const []Pt): a[0].x=4"),
            ("method", "struct Pt: x uint\nPt.add(): x++\nf(a const []Pt): a[0].add()"),
            ("inner", "struct View: data []uint\nf(a const []View):\n v=a[0].data\n v[0]=2"),
            ("sub", "f(a const []uint):\n b=a[1..]\n b[0]=4"),
            ("ptr", "f(a const []uint):\n p=&a[0]\n *p=3"),
            ("mixed", "f(a const []uint,b []uint,c bool):\n s=if c: a else: b\n s[0]=4"),
            ("inferred", "const DATA uint[_]=[1,2]\nf():\n s=DATA[..]\n s[0]=3"),
            ("array", "const DATA uint[_]=[1,2]\nf():\n s []uint=DATA[..]\n _=s[0]"),
        )
    ],
    *[
        _check("const_" + name, code, "err:E116")
        for name, code in (
            ("alias", "f(a const []uint):\n b []uint=a\n b[0]=2"),
            ("addr", "f(a const []uint) *uint: &a[0]"),
            ("to_bytes", "f(a const []byte) bytes: a"),
            ("return", "f(a const []uint) []uint: a[1..]"),
            ("arg", "take(a []uint): a[0]=2\nf(a const []uint): take(a)"),
            ("generic", "take<T>(a []T): a[0]=a[1]\nf(a const []uint): take(a)"),
        )
    ],
    _check("const_cast", "f(a const []uint) []uint: a as []uint", "err:E105"),
    _check("const_overlap", "copy(x []uint,y const []uint): x[0]=y[1]\nf(a []uint): copy(a,a)"),
    _check("const_stale", "f():\n a=[1,2]\n v const []uint=a\n a[0]=4\n _=v[0]", "err:E130"),
    Case(
        "slice_inline_fields", "temporal", "run", "pass",
        """struct Row:
 left,right byte[4]
 count uint
copy(dst,src bytes): dst[0]=src[0]
add(ptr *uint,s str): *ptr+=s[0] as uint
Row.go(n uint):
 copy(left[..n],self.right[..n])
 add(&count,left[..n] as str)
 copy(right,left[..n])
main():
 r=Row{}
 r.right[0]=3
 r.go(1)
 assert(r.count==3 && r.left[0]==3)
 r.left[0]=4
 copy(r.right[..1],r.left[..1])
 add(&r.count,r.right[..1] as str)
 r.right[0]=5
 copy(r.left[..1],r.right)
 assert(r.count==7 && r.left[0]==5)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case("slice_indexed_receiver", "temporal", "run", "pass", """import std/vec
struct Cell: n byte
Cell.fill(dst bytes,off uint=0) { dst[off]=n; n++ }
struct Row: cells vec.Vec<Cell>, left,right vec.Vec<byte>
copy(dst bytes, source const []byte): dst[0]=source[0]
Row.flush():
 cells[0].fill(left[..])
 copy(right[..],left.as_slice())
main() uses alloc:
 r=Row{cells=vec.new() left=vec.zeros(1) right=vec.zeros(2)}
 r.cells.push(Cell{7})
 r.flush()
 (&r.cells[0]).fill(dst=r.left[..1])
 copy(r.right[1..],r.left[..])
 assert(r.left[0]==8 && r.right[0]==7 && r.right[1]==8 && r.cells[0].n==9)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("slice_owned_element_args", "temporal", "run", "pass", _OWNED_ELEMENT_ARGS + """line=row.left.as_str()
 saved=line
 if choose(): saved=row.left.as_str()
 append(saved,&row.right)
 assert(row.right.as_str()=="ba")
 append(row.right.as_str(),&row.left)
 assert(row.left.as_str()=="aba")
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    *[
        _check("owned_element_same_" + field, _OWNED_ELEMENT_ARGS +
               f"line=row.{field}.as_str()\n append(line,&row.{field})")
        for field in ("left", "right")
    ],
    _check("owned_element_join", _OWNED_ELEMENT_ARGS + """line=row.left.as_str()
 if choose(): line=row.right.as_str()
 append(line,&row.right)"""),
    _check("owned_element_growth", _OWNED_ELEMENT_ARGS + """line=row.left.as_str()
 rows.reserve(1000)
 _=line.len""", "err:E130"),
    _check("owned_element_move", _OWNED_ELEMENT_ARGS + """line=row.left.as_str()
 moved=rows
 _=line.len+moved.len""", "err:E130"),
    _check("indexed_same", """import std/vec
struct Cell: n byte
Cell.mix(dst []Cell): dst[0].n=n
struct Row: cells vec.Vec<Cell>
Row.go(): cells[0].mix(self.cells[..])"""),
    _check("indexed_stored", """import std/vec
struct Cell: p *byte
Cell.fill(dst bytes): dst[0]=*p
struct Row: cells vec.Vec<Cell>, buf vec.Vec<byte>
Row.go(): cells[0].fill(buf[..])"""),
    _check("indexed_retained", """import std/vec
struct Cell: n byte
Cell.view(dst bytes) bytes: dst
struct Row: cells vec.Vec<Cell>, buf vec.Vec<byte>
Row.go() bytes: cells[0].view(buf[..])"""),
    _check("inline_rebound", """import std/str
struct Log: src,dst str.Buf
Log.repeat(again bool) uses alloc:
 text=src.as_str()
 while again:
  dst.push(text)
  text=dst.as_str()"""),
    _check("inline_same", _WRITE + """struct Row: data byte[4]
Row.go(): write(data[..],self.data[..])"""),
    _check("inline_stored", """struct Row: data byte[4], view bytes
read(p *bytes,s bytes): _=s.len
Row.go(): read(&view,data[..])"""),
    _check("inline_whole", """struct Row: data byte[4]
read(r *Row,s str): _=s.len
run():
 r=Row{}
 read(&r,r.data[..] as str)"""),
    _check("inline_retained", """struct Row: a,b byte[4]
keep(x,y bytes) bytes: x
run():
 r=Row{}
 _=keep(r.a[..],r.b[..])"""),
    Case(
        "slice_independent_array_copy", "temporal", "run", "pass",
        """copy(x byte[4],y bytes): y[0]=x[0]+1
main():
 a byte[4]=[1,2,3,4]
 b=a
 v bytes=a
 v=b
 copy(a,a)
 assert(a[0]==2 && v[0]==1)
 v[0]=4
 assert(b[0]==4 && a[0]==2)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    *[
        _check(name, _WRITE + _ARRAY + stmt)
        for name, stmt in (
            ("overlap", "write(a[..3],a[2..])"),
            ("same", "write(a[..],a[..])"),
            ("reversed", "write(a[2..1],a[2..])"),
            ("past_end", "write(a[..2],a[2..5])"),
            ("truncated", "write(a[..2],a[(256 as byte)..4])"),
            ("arithmetic", "write(a[..m+1],a[m..])"),
            ("dynamic_overlap", "write(a[m..],a[m..])"),
            ("dynamic_limit", "write(a[..m],a[m..5])"),
            ("dynamic_indirect", "f=write\n f(a[..m],a[m..])"),
            ("implicit_both", "write(a,a)"),
            ("implicit_one", "write(a[..2],a)"),
            ("typed", "v bytes=a\n write(a,v)"),
            ("typed_subrange", "v bytes=a\n write(a[..2],v[..2])"),
            ("copied", "v bytes=a\n t=v\n write(t,a)"),
            ("indirect", "f=write\n f(a[..2],a[2..])"),
        )
    ],
    _check("parameter", _WRITE + "run(a bytes): write(a[..3],a[2..])"),
    _check("parameter_copy", _WRITE + "run(s bytes):\n v=s\n write(v,s)"),
    _check("parameter_join", _WRITE + "run(s,t bytes,b bool):\n v=t\n if b: v=s[..]\n write(s,v)"),
    _check("parameter_return", _WRITE + "id(x bytes) bytes: x\nrun(s bytes): write(id(s),s[..])"),
    _check("parameter_rebind", _WRITE + "run(s,t bytes):\n old=s\n s=t\n write(old,s)", "pass"),
    _check("parameter_update", _WRITE + "run(s,t bytes):\n v=s\n v=t\n write(v,s)", "pass"),
    _check("parameter_typed", "set(x,y []uint): x[0]=y[0]\nrun(a []uint):\n v=a[..]\n set(a,v)"),
    *[
        _check("parameter_" + name, f"copy(x,y []{t}): x[0]=y[0]\nrun(s []{t}):\n v=s[..]\n copy(s,v)")
        for name, t in (("strings", "str"), ("buffers", "bytes"), ("pointers", "*uint"))
    ],
    _check("string_slot", """copy(x []str,y str): x[0]=y
first(x []str) str: x[0]
run(s []str): copy(s,first(s))""", "pass"),
    _check("string_owner", """write(x bytes,y str): x[0]=y[0]
run(s []str,b bool,x bytes):
 v=[x as str]
 rows []str=if b: s else: v[..]
 write(x,rows[0])"""),
    _check("record_copy", """import std/vec
struct Row: n uint, s str
run(rows []Row) uses alloc mem:
 v=vec.new<Row>()
 for r in rows: v.push(r)""", "pass"),
    _check("iter_pointee", "run(s []*uint): for p in s: *p=1", "pass"),
    _check("iter_pointer_name", """run(s []*uint):
 for p in s:
  q=p
  *q=1""", "pass"),
    _check("iter_call", """set(p *uint): *p=1
run(s []*uint): for p in s: set(p)""", "pass"),
    _check("iter_slot_address", """run(s []*uint):
 for p in s:
  q=&s[0]
  *q=p""", "err:E130"),
    _check("iter_slot_call", """replace(p **uint): *p=*p
run(s []*uint): for p in s: replace(&s[0])""", "err:E130"),
    _check("iter_nested", """run(s []*uint,t []uint):
 for p in s:
  for i in t: *p=i
  s[0]=p""", "err:E130"),
    _check("iter_after", """run(s []*uint,t []uint):
 for p in s:
  for i in t: *p=i
 s[0]=s[1]""", "pass"),
    _check("iter_table", "run(s []*uint): for p in s: s[0]=p", "err:E130"),
    _check("iter_table_alias", """run(s []*uint):
 t=s
 for p in s: t[0]=p""", "err:E130"),
    _check("iter_pointer_pair", """pair(p,q *uint): *p=*q
run(s []*uint): for p in s: pair(p,s[0])"""),
    *slice_storage.CASES,
]
