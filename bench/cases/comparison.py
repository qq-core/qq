"""Comparison and membership operand contracts."""

from . import ALL_RT_INTERP_PROFILES, Case

_FLOAT_REPAIR = "Use 'if value == other:' to compare floats"


def _reject(name, code, count, hint):
    return Case("compare_" + name, "arith", "check", "err:E116", code,
                min_count=count, must_contain=(hint,), selfhost_strict=True)


def _nested_peers():
    neg = "- " * 34 + "0.1"
    zeros = "+0" * 34
    return f"""nested(x f32):
 assert(x!={neg} && {neg}!=x)
 assert(!(x in (0.1{zeros},0.5)) && !(0.1{zeros} in x,0.5))
 assert({neg}<x<0.5 && 0.5>x>0.1{zeros})
 assert(x==(0.1 as f32){zeros})
"""


CASES = [
    Case("compare_condition_args", "arith", "run", "pass", """sum(a,b uint): a+b
pick(k uint):
 sum(if k in 1,2: 10 elif k in 3,4: 20 else: 30,5)
flag(ok bool,n uint) uint: if ok: n else: 0
main():
 assert(pick(2)==15 && pick(4)==25 && pick(5)==35)
 k=4
 assert(sum(match k in 2,4 { true: 7, false: 0 },3)==10)
 assert(flag(k in 4,7)==7 && flag(k in 1,4)==0)
 assert(sum(if flag(k in 4,7)==7: 2 else: 0,3)==5)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("compare_float_peer", "arith", "run", "pass", _nested_peers() + """const TINY=1e-300
const NEAR=1.00000001
const EQ=(1.0 as f32)==NEAR
const GT=TINY > (0.0 as f32)
const LARGE=1e300 > (3.0e38 as f32)
enum Tag: no, yes(uint)
zero<T>(k uint) T: 0
forward<U>(one f32,k uint,opt ?uint) bool:
 one<(if v=opt: 0.0 else: (if k==0: NEAR else: zero<U>(k)))
integer_order(k uint,b byte) bool: 0<(match k {0:300,_:1})<b
branches(one f32,k uint,opt ?uint,t Tag):
 a=one<(if k==0: (if k==0: NEAR else: 0.0 as f64) elif v=opt: 1.0 else: 0.0)
 b=one<(if v=opt: 1.0 elif k==0: (if k==0: NEAR else: 0.0 as f64) else: 0.0)
 assert(a&&b)
 c=one<(if k==1: 0.0 elif k==0: (if k==0: NEAR else: 0.0 as f64) else { _=k; 0.0 })
 d=one<(if k==1: 0.0 elif k==2 { _=k; 0.0 } else: (if k==0: NEAR else: 0.0 as f64))
 assert(c&&d)
 e=one<(match t { .no: (if k==0: NEAR else: 0.0 as f64), .yes(v): 0.0 })
 assert(e&&(one<(match t { .yes(v): 0.0, .no: (if k==0: NEAR else: 0.0 as f64) })))
 assert(!((if k==0: NEAR else: zero(k)) in one,2.0))
 assert(!forward<f32>(one,k,opt)&&forward<f64>(one,k,opt))
 assert(!integer_order(k,5))
struct Gauge: value f32
Gauge.get_zero<T>() T: 0
ident<T>(x T) T: x
width(one f32,k uint,g Gauge,opt ?Gauge):
 assert(one<(if v=opt: v.get_zero() else: NEAR))
 assert(one==(if v=opt: 0.0 else: (if k==0: NEAR else: g.value)))
 assert((if v=opt: 0.0 else: (if k==0: NEAR else: ident(one)))==one)
default_value<T>(v T=0,k uint=0) T: v
peers(x f32,y f64,k uint,opt ?Gauge):
 assert(x==(if k==0: default_value(k=k) elif k==1: ident(x) else: NEAR))
 assert(x==(if k==1: ident(x) elif k==0: default_value() else: NEAR))
 assert(x==(if g=opt: g.get_zero() elif k==0: 0.0 as f32 else: NEAR))
 narrow=if k==2: NEAR else: x
 wide=if k==2: NEAR else: y
 assert(narrow.size==4&&wide.size==8)
 assert(x==y+narrow&&x==narrow+y&&x<x+wide-x&&x<wide+x-x)
 assert(x==y+(if k==2: NEAR else: x)&&x==(if k==2: NEAR else: x)+y)
 assert(x<x+(if k==2: NEAR else: y)-x&&x<(if k==2: NEAR else: y)+x-x)
Gauge.compare(x f32,k uint):
 assert(x==(if k==0: default_value(k=k) elif k==1: ident(x) else: NEAR))
generic_peers(x f32,y f64,k uint,g Gauge,o,p ?Gauge):
 assert(x==(if k==0: g.get_zero() elif k==1: ident(x) else: NEAR))
 assert(x==(if s=o: s.get_zero() elif t=p: t.value else: NEAR))
 assert(x<(if k==2: NEAR elif k==0: ident(x) else: y))
 assert((16777216.0 as f32)<(if k==2: 16777217 elif k==0: ident(x) else: y))
 g.compare(x,k)
const SHADOW=NEAR
miss<T>() T!bad: fail bad
shadowed(one f32,b bool):
 assert(one==(miss() catch {bad:trust {
  a=one; p=a*a; c=p*p; d=c*c; e=d*d; f=e*e; g=f*f; h=g*g; i=h*h
  if b: NEAR else: i
 }}))
 assert(one==(miss() catch {bad:trust {SHADOW f32=NEAR; y=SHADOW+0.0; if b: NEAR else: y}}))
 assert((miss() catch {bad:trust {SHADOW f32=NEAR; if b: NEAR else: ident(-(-SHADOW))}})==one)
absent<T>() ?T: none
choose<T>() T!first|second: fail first
check_handler(one f32) bool: one<(choose() catch {first: NEAR, second: return false})
fall<T>() ?T!bad: fail bad
optional<T>() ?T!bad: none
propagate(one f32) bool!bad: ((optional()?)??NEAR)>one
small_zero() f32: 0.0
wide_zero() f64: 0.0
fallback(one f32,b bool) bool:
 if !(((if b: none else: return false)??NEAR)>one): return false
 if !(one<((fall() catch {bad:none})??NEAR)): return false
 if !((miss() catch {bad:if b: NEAR else: return false})>one): return false
 if !(one==(miss() catch {bad:if b: NEAR else: small_zero()})): return false
 if !(one<(miss() catch {bad:if b: NEAR else: wide_zero()})): return false
 if !(one==(miss() catch {bad:absent<f32>()??NEAR})): return false
 if !((miss() catch {bad:if b: NEAR else: ident<f64>(0.0)})>one): return false
 (miss() catch {bad:trust {x f32=NEAR; x}})==one
deep<T>() ? ?T: none
enum Scale: small(f32), large(f64)
through_try(one f32,ok bool) bool!bad:
 a=one<(trust { if ok: NEAR else: fail bad })?
 b=(trust { if ok: NEAR else: fail bad })?>one
 a&&b
result_width(one f32,ok bool,s Scale,o ?f32):
 assert(through_try(one,ok) catch {bad:false})
 assert(one<((none??none)??NEAR)&&((none??none)??NEAR)>one)
 assert(one<((if ok: NEAR else: none)??0.0)&&((if ok: NEAR else: none)??0.0)>one)
 assert(one<((match ok {true: NEAR,false:none})??0.0))
 assert(one==(none??(0.0 as f64)+(if ok: NEAR else: one)))
 assert((miss() catch {bad:(if ok: NEAR else: one)+(0.0 as f64)})==one)
 assert(one==(match s { .small(x): if ok: NEAR else: x, .large(y): y }))
 assert((match s { .large(y): y, .small(x): (if ok: NEAR else: x) })==one)
 assert(one==((0.0 as f64)+(o??ident(NEAR))))
 assert(one==((0.0 as f64)+(miss<f32>() catch {bad:ident(1.00000001)})))
 assert(one<((deep<f64>()??none)??NEAR)&&((deep<f32>()??none)??NEAR)==one)
 assert(one==((0.0 as f64)+(if ok: NEAR else: (ident(o)??0.0))))
payload_width<U>(k uint,one f32,wide f64,o U,xs []?f32):
 assert(one<(if k==0: NEAR elif k==1: ident<U>(o)??0.0 else: wide))
 assert(one<(if k==0: NEAR elif k==1: (o as U)??0.0 else: wide))
 assert(one<(if k==0: NEAR elif k==1: ident(ident(o as U))??0.0 else: wide))
 assert(one==(if k==0 { _=k; NEAR } else { a ?f32=none; a??0.0 }))
 assert(one==(if k==0 { _=k; NEAR } else { a=o as U; a??0.0 }))
 assert(one<(if k==0: NEAR elif k==1: (xs?[0]??none)??0.0 else: wide))
 assert(one==(if k==0 { _=k; NEAR } else { _=k; ident<?f32>(none)??0.0 }))
wrapped(one f32,small ?f32):
 xs []?f32
 payload_width<?f32>(0,one,0.0,small,xs)
 result_width(one,true,.small(0.0),small)
 shadowed(one,true)
 shadowed(one,false)
 high=[NEAR,NEAR]
 low=[one,one]
 assert(one<(miss() catch {bad:high[0]})&&(miss() catch {bad:ident(low[0])})==one)
 assert((miss() catch {bad:trust {x=NEAR; x}})>one)
 assert(fallback(one,true)&&!fallback(one,false))
 assert(propagate(one) catch {bad:false})
 assert(one<(trust: 1.00000001)&&(trust: NEAR)>one)
 assert(one<(none??1.00000001)&&(none??NEAR)>one)
 assert(one==(small??NEAR)&&one==(trust: NEAR as f32))
 assert(one<(miss() catch {bad:NEAR})&&(miss() catch {bad:NEAR})>one)
 assert(one==(miss<f32>() catch {bad:NEAR})&&one<(miss<f64>() catch {bad:NEAR}))
 assert(one<(trust: none??NEAR)<2.0)
 assert(!(one in ((trust: NEAR),2.0)))
 assert(check_handler(one))
 assert(one<(absent()??NEAR)&&(absent()??NEAR)>one)
 assert(one<(trust: if true: NEAR else: 0.0))
 assert((miss() catch {bad:trust: NEAR})>one)
grouped(v f64,x f32,b bool):
 // The sum rounds to 16777216 in f32, so only f64 leaves one.
 assert((if b: v else: 0.0 as f64) in (16777216+1-16777216,x))
 assert(16777217>(match b {true:v,false:0.0})<x)
 assert((trust: 1.0) in (16777216+1-16777216,x))
 assert(!(16777216+1-16777216 in ((if b: x else: 0.0 as f32),v)))
probe(z,one f32,k uint):
 assert(-TINY<z<TINY && z<1e-300 && 1e-300>z)
 assert(one<NEAR && NEAR>one && -one> -1.00000001)
 assert(one<(match k {0:NEAR,_:0.0}) && (match k {0:NEAR,_:0.0})>one)
 assert(one==(match k {0:NEAR,_:0.0 as f32}))
 assert(one<(match k {0:NEAR,_:0.0 as f64}) && one<(if k==0: NEAR else: 0.0 as f64))
 assert(one<(match k {0:1,_:2})+0.00000001)
 assert(!(one in NEAR,2.0) && !(NEAR in one,2.0))
 assert((one in NEAR,1.0) && (1.0 in one,NEAR))
 assert(one==NEAR as f32 && (one+NEAR).size==4)
main():
 assert(!EQ && GT && LARGE)
 nested(0.1)
 wrapped(1.0,none)
 grouped(1.0,2.0,true)
 probe(0.0,1.0,0)
 branches(1.0,0,none,.no)
 width(1.0,0,Gauge{0.0},none)
 peers(1.0,0.0,2,none)
 generic_peers(1.0,0.0,2,Gauge{0.0},none,none)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    _reject("float_integer", """exact(x f32) bool: x==16777217
""", 1, "not exactly representable"),
    Case("compare_views", "arith", "run", "pass", r"""same(s str,b bytes,v []byte,r const []byte) bool:
 s==b&&b==v&&v==r&&r==s&&r!="ab"&&(s in "no",v)&&(b in r,"no")&&!(r in "no","ab")
main():
 a byte[3]=[97,0,98]
 b byte[3]=[97,0,98]
 assert(same("a\x00b",a,b,"a\x00b"))
 assert(("a" in "x","a")&&!("" in "a","b"))
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("compare_views_bulk", "arith", "run", "pass", """same(a,b const []byte) bool: a==b

main():
 left byte[165]
 right byte[169]
 for i..162:
  v byte=i&127
  left[i+1]=v
  right[i+3]=v
 for n..161:
  assert(same(left[1..1+n],right[3..3+n]))
  assert(same(left[1..1+n],left[1..1+n]))
  assert(!same(left[1..1+n],right[3..4+n]))
  for i..n:
   pos=i+3
   right[pos]^=0x80
   assert(!same(left[1..1+n],right[3..3+n]))
   right[pos]^=0x80
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("compare_buffer", "arith", "run", "pass", """import std/str
left(s str) bool uses alloc { b=str.buf_from("ab"); b==s }
right(s str) bool uses alloc { b=str.buf_from("ab"); s!=b }
member(s str) bool uses alloc { b=str.buf_from("ab"); s in "x",b }
both() bool uses alloc { b=str.buf_from("ab"); c=str.buf_from("ab"); b==c }
main() uses alloc:
 assert(left("ab") && !left("cd"))
 assert(right("cd") && !right("ab"))
 assert(member("ab") && member("x") && !member("z"))
 assert(both())
 assert(str.buf_from("hi")=="hi" && "hi"==str.buf_from("hi"))
 assert(str.buf_from("hi")!="no" && (str.buf_from("hi") in "no",str.buf_from("hi")))
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    _reject("mixed", """a(s str) bool: s==0
b(s bytes) bool: 0!=s
c(v []byte) bool: v in 1,2
d(s const []byte) bool: 1 in s
e(s str) bool: s=="x"==1
""", 5, "byte comparison requires"),
    _reject("slices", """compare(a []uint,b const []uint) bool: a==b
member(a []uint,b []uint) bool: a in b
""", 2, "compare lengths and elements"),
    Case("compare_ordering", "arith", "check", "err:E116", """less(s str) bool: s<"z"
after(a bytes,b const []byte) bool: a>=b
""", min_count=2, must_contain=("str.cmp(a, b)",), must_not_contain_re="&&", selfhost_strict=True),
    Case("compare_byte_chain", "arith", "check", "err:E116", """chain(s str) bool: "a"==s=="a"
""", must_contain=("split chained byte comparisons with '&&'",),
         must_not_contain_re=r"(?s)error\[E116\].*error\[E116\]", selfhost_strict=True),
    Case("compare_membership", "arith", "run", "pass", """const ONE=1
const NEG=-1
ok(i int,u uint,b byte) bool:
 (i in b,3)&&(ONE in i,u)&&(ONE in u,i)&&(1 in b,-1)&&!(1 in NEG)&&!(1 in -1)
bound(i int,u uint) bool:
 b byte=u&127
 i in b
main():
 assert(ok(1,2,1)&&bound(1,257)&&!bound(-1,255))
 x i8=-128
 assert((-128 in x)&&(x in -128,127))
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("compare_member_reflected_kind", "arith", "run", "pass", """accept<T>(x T) bool:
 if T.kind in "str","float": return true
 elif T.kind in "uint","int": return false
 else: comptime_error("unsupported reflected kind")
main():
 assert(accept("hello")&&accept(1.5)&&!accept<uint>(1))
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("compare_member_reflected_item", "arith", "run", "pass", """pick<T>() uint:
 n = if "str" in "bytes",T.kind: 7 else: comptime_error("text kind expected")
 n
main(): assert(pick<str>()==7)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    _reject("member_reflected_incompatible", """probe<T>():
 if T.kind in "str",5: return
main(): probe<str>()
""", 1, "byte comparison requires"),
    _reject("member_reflected_logic_operand", """probe<T>():
 if T.kind in "str",(false || "float"): return
main(): probe<str>()
""", 1, "logical operators require scalar operands"),
    Case("compare_member_reflected_unknown", "arith", "check", "err:E108", """probe<T>():
 if T.kind in "str",missing: return
main(): probe<str>()
""", must_contain=("missing",), selfhost_strict=True),
    _reject("member_reflected_live_error", """probe<T>():
 if T.kind in "float","str": comptime_error("selected reflected kind")
main(): probe<str>()
""", 1, "selected reflected kind"),
    _reject("member_sign", """const U uint=1
a(u uint,i int) bool: u in i
b(i int) bool: i in 0,U
c(x i8,y byte) bool: x in y
d(i int,u uint) bool: 0x8000000000000000 in i,u
""", 4, "cannot compare signed and unsigned integers"),
    _reject("member_range", """a(u uint) bool: -1 in u
b(x int) bool: 0x8000_0000_0000_0000 in x
c(v byte) byte: v+300
""", 3, "out of range"),
    _reject("chain_sign", """a(x byte) bool: x < -1 < 0xffff_ffff_ffff_ffff
b(x word) bool: 0xffff_ffff_ffff_ffff < -1 < x
""", 2, "cannot compare signed and unsigned integers"),
    Case("compare_overflow", "arith", "check", "err:E116", """const HUGE=0xffff_ffff_ffff_ffff+1
const NEG=-0x8000_0000_0000_0000*2
chain(b byte) bool: b < HUGE < 3
member(s int) bool: HUGE in s, 0
signed(x i32) bool: [x,NEG][0]<x
unsigned(x uint) bool: [x,NEG][0]<x
""", min_count=5, must_contain=("'HUGE' (overflow) out of range for 'uint'", "cannot compare signed and unsigned",
                                "'NEG' (overflow) out of range for 'int'", "'NEG' (overflow) out of range for 'uint'"),
         must_not_contain_re="out of range for '(?:byte|i32)'|type mismatch", selfhost_strict=True),
    Case("compare_exact", "arith", "run", "pass", """const N=-1
const P=1
const B=300
const M=0xffff_ffff_ffff_ffff
wide(b byte) bool:
 -1<b<300&&N<b<B&& -P<b<M&&!(300 in b)&&!(-1 in b)
mixed(u uint,i int) bool:
 (-N in u,i)&&(-0 in i,u)&&(1 in N,-N)
between(u uint) bool: N< -N<u
main():
 assert(wide(0)&&wide(255))
 assert(mixed(1,0)&&mixed(0,1)&&!mixed(M,0))
 assert(between(M)&&!between(1))
 assert(-0<M&&M> -0&& -N>N)
 x int=0
 assert(-1<x<4294967296)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("match_float_constant_values", "arith", "check", "err:E116", """import values
const SINGLE f32 = 1.5
const DOUBLE = 2.5
const INTEGER = 1

single(x f32) uint:
 match x:
  SINGLE: 1
  _: 0

double(x f64) uint:
 match x:
  DOUBLE | INTEGER: 1
  _: 0

integer(x uint) uint:
 match x:
  values.FRACTION: 1
  _: 0
""", extra_files=(("values.qq", "const FRACTION f64 = 1.5\n"),),
         # DOUBLE and INTEGER share the source position of their match arm.
         min_count=4, repeat_error_at="13:3", must_contain=(_FLOAT_REPAIR,), selfhost_strict=True),
    Case("match_float_literal_values", "arith", "check", "err:E116", """pick(x f64) uint:
 match x:
  -1: 1
  'a': 2
  "z": 3
  _: 0
""", min_count=3, must_contain=(_FLOAT_REPAIR,), selfhost_strict=True),
    Case("match_float_wildcard_and_if", "arith", "run", "pass", """const FRACTION f64 = 1.5
const SINGLE f32 = 2.5
pick(x f64) uint: if x == FRACTION: 7 else: 0
same(x f32) bool: x == SINGLE
wild(x f32) uint:
 match x:
  _: 9
main():
 assert(pick(1.5) == 7 && pick(1.0) == 0)
 assert(same(2.5) && !same(3.0))
 assert(wild(1.5) == 9)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
]
