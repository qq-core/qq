from . import ALL_RT_INTERP_PROFILES, Case

CASES = [
    Case(
        "float_width_operands", "arith", "run", "pass",
        """mut trace=0
small(x f32,n uint) f32 uses state { trace=trace*10+n; x }
big(x f64,n uint) f64 uses state { trace=trace*10+n; x }
mix(x,y f64,z f32) f64: x*z+y
choose(x f32,y f64) uint: if x<y: 7 else: 8
main() uses state:
 a f32=2.5
 b=3.5
 near=3.500000000001
 c f32=3.5
 assert(a+b==6.0 && b+a==6.0)
 assert(mix(b,1.0,a)==9.75 && choose(c,b)==8)
 assert(c==b && b==c && c<near)
 x=b
 x+=a
 d f64[1]
 d[0]=b
 d[0]+=a
 assert(x==6.0 && d[0]==6.0)
 assert(small(a,1)+big(b,2)==6.0 && trace==12)
 trace=0
 assert(small(a,1)<big(b,2)<=small(c,3))
 assert(trace==123)
 trace=0
 assert(!(big(b,1)<small(a,2)<big(b,3)))
 assert(trace==12)
 trace=0
 assert((big(b,1) in small(a,2),small(c,3),big(b,4)))
 assert(trace==123)
 assert((small(c,5) in big(b,6),small(a,7)))
 assert(trace==12356)
 assert((c in a,c) && (b in b) && !(c in near))
 nan=0.0/0.0
 assert((-0.0 in 0.0) && !(nan in nan))
""",
        profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "float_call_liveness", "arith", "run", "pass",
        """struct Owner: n uint
mut trace=0
Owner.close() uses state: trace=trace*10+n
calc(x,y f64) f64: (x+y)*(x-y)
member(v,x,y f64) bool: v in calc(x,y)
product(v,x,y f64) f64: (v+1.0)*calc(x,y)
live(a,b,c,d,e,f f32) f64: calc(e,f)+a+b+c+d+e+f
main() uses state:
 Owner{1}
 assert(trace==1)
 assert(member(21,5,2) && !member(22,5,2))
 assert(product(4,5,2)==105)
 assert(live(5,2,3,4,6,1)==56)
""",
        profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case("float_integer_context", "arith", "run", "pass", """const K=3
const N=-3
f(x f32=K) f32: x
g(x f64=1/2) f64: x
pick(x,y f64) f64:
 a f64=if x<y: 13 else: 42
 a
wide(x f32) f64: 1+x
main():
 assert(2.0+132==134&&132+2.0==134&&3*2.5==7.5&&2.5*3==7.5)
 assert(N*2.5==-7.5&&-2.5*K==-7.5&&-3*-2.5==7.5)
 assert(f()==3.0&&g()==0.5&&pick(1,2)==13&&pick(2,1)==42)
 assert(0<2.5<3&&-3<-2.5<0&&wide(16777216)==16777216)
 x f32=16777218
 y f64=9223372036854775808
 assert(x==16777218.0&&y==0x8000000000000000)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("float_const_fold", "arith", "run", "pass", """const Half f64=1/2
const A f64[4]=[1/2,3*2.5,-(1/4),9007199254740994]
const R f32=16777216+1-16777216
const C=1.25+2.75
const D=1.5*3
const E=4<4.25
mut G f64=1/2
calc() f64 uses div: 1/2
main() uses state div:
 assert(Half==0.5&&A[0]==Half&&G==Half&&calc()==Half)
 assert(A[1]==7.5&&A[2]==-0.25&&A[3]==9007199254740994.0)
 assert(R==0&&C==4&&D==4.5&&E)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("float_inference_membership", "arith", "run", "pass", """one<T>() T: 1 as T
member(b byte,u uint) bool: (300 in b,u)&&(300 in u,b)
main():
 assert(member(3,300)&&!(-1 in one(),2))
 assert((1.0 in one(),2))
 x f32=2
 assert((x in 1,2)&&(2 in x,3))
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("float_integer_inexact", "arith", "check", "err:E116", """const N=9007199254740993
a() f32: 16777217
b() f64: -9007199254740993
c(x f64) f64: N+x
""", min_count=3, selfhost_strict=True),
    Case("float_const_inexact", "arith", "check", "err:E116", """const Bad f32=16777217
const A f64[1]=[9007199254740993]
""", min_count=2, selfhost_strict=True),
    Case("float_typed_mixed", "arith", "check", "err:E116", """a(n uint) uint: n*2.5
b(n int) bool: n<2.5
c(n uint) bool: 1.0 in n,2
""", min_count=3, selfhost_strict=True),
    Case("float_integer_ops", "arith", "check", "err:E116", """a(x f64) f64: x%2
b(x f64) f64: ~x
c(x f64) f64: x&7
d() { x=4.0; x<<=2 }
e() { x=3; x<<=true; x>>=1.5 }
f(x word,b bool) word: x>>b
g(b bool) bool: b<<b
const BAD_SHIFT=1<<true
""", min_count=9, must_contain=("shift count must be an integer, got 'bool'",), selfhost_strict=True),
    Case("f32_literal_context", "arith", "run", "pass", """import std/math
import std/math_f32
const HALF = 0.5
const THIRD = 1.0 / 3.0
const NEG_HALF = -HALF
struct Pt: x, y f32
take_f32(x f32) f32: x
id<T>(x T) T: x
ret_lit() f32: 0.5
ret_pi() f32: math.PI
pick_if(c, d bool, t f32): if c: 0.5 elif d: 1 else: t
pick_match(k uint, t f32): match k { 0: 0.5, 1: 0, _: t }
main():
 t f32 = 0.25
 u = 1.0 - t
 poly = 3.0 * t * t - 2.0 * t * t * t
 c1 = 2.0 * 3.0 * t
 c2 = (1.0 - 0.25) * t
 c3 = (1.0 / 3.0) * t
 c4 = -(1.0 + 0.5) * t
 c5 = (1 + 2) * t
 c6 = (if t < 0.5: 0.5 else: 1.0) * t
 c7 = HALF * t + NEG_HALF
 c8 = math.PI * t
 assert(u.size == 4 && poly.size == 4 && c1.size == 4 && c2.size == 4 && c3.size == 4 && c4.size == 4 && c5.size == 4 && c6.size == 4 && c7.size == 4 && c8.size == 4)
 assert(u == 0.75 && c1 == 1.5 && c2 == 0.1875 && c4 == -0.375 && c5 == 0.75 && c6 == 0.125 && c7 == -0.375)
 third f32 = 1.0 / 3.0
 assert(1.0 / 3.0 < third && third > 1.0 / 3.0 && THIRD < third && third == THIRD as f32)
 assert(1 / 2 > t && 0.0 <= t <= 1.0 && 0.5 > t && t < 0.5)
 assert((0.5 + 0.25 in u, 1.0) && (u in 0.25, 0.75))
 assert(take_f32(0.5) == 0.5 && take_f32(-1.0) == -1.0 && take_f32(ret_lit()) == 0.5)
 assert(ret_pi() > math.PI && take_f32(ret_pi()) == math.PI as f32)
 assert(math.f64_bits(take_f32(-0.0) as f64) == 0x8000_0000_0000_0000)
 assert(math.f64_bits(take_f32(0.1) as f64) == 0x3fb9_9999_a000_0000)
 assert(math.f64_bits(take_f32(1e-45) as f64) == 0x36a0_0000_0000_0000)
 assert(take_f32(1.000000059604644775390625) == 1.0)
 assert(take_f32(1.000000059604645) as f64 == 1.00000011920928955078125)
 g1 f32 = id(1.0 + 0.5); g2 f32 = id(math.PI)
 assert(g1 == 1.5 && g2 > math.PI && g2 == math.PI as f32)
 p = Pt{0.5, -1.0}
 arr f32[2] = [0.5, -1.0]; arr[0] = 0.25; arr[1] += 0.5
 a1 = [0.5, t]; a2 = [1, t]
 assert(p.x == 0.5 && p.y == -1.0 && arr[0] == 0.25 && arr[1] == -0.5 && a1[0].size == 4 && a2[0].size == 4 && a1[0] == 0.5 && a2[0] == 1.0)
 i1 = pick_if(true, false, t); i2 = pick_if(false, true, t); m1 = pick_match(0, t); m2 = pick_match(1, t)
 assert(i1.size == 4 && i2.size == 4 && m1.size == 4 && m2.size == 4 && i1 == 0.5 && i2 == 1.0 && m1 == 0.5 && m2 == 0.0)
 def_half = HALF
 assert(def_half.size == 8 && def_half == 0.5)
 b byte = 1
 sum_u = (200 + 200) + b; arr_u = [256, b]; if_u = if false: 256 else: b
 assert(sum_u == 401 && arr_u[0] == 256 && arr_u[1] == 1 && if_u == 1)
 assert(math.abs_f32(poly - math.smoothstep_f32(0.0, 1.0, t)) == 0.0 && math.lerp_f32(0.0, 4.0, t) == 1.0)
 assert(math.abs_f32(math.sin_f32(math.PI * 0.5) - 1.0) < 1e-6 && math.abs_f32(math_f32.cos_f32(math_f32.PI) + 1.0) < 1e-6)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("f32_narrow_err", "arith", "check", "err:E116", """const HALF = 0.5
const F64 f64 = 0.5
const CASTED = 0.5 as f64
const BAD f32 = F64
take_f32(x f32) f32: x
r1(y f64) f32: y
r2(a f32, y f64) f32: a + y
r3() f32: F64
r4() f32: CASTED
r5(y f64):
 x f32 = y
 x += y
 _ = take_f32(y)
 g = HALF
 z f32 = g
 _ = x + z
r6(v f64) ?f32: v
""", min_count=10, selfhost_strict=True,
         must_contain=("check range and precision before 'y as f32'",
                       "check range and precision before 'as f32'",
                       "expected '?f32', got 'f64' (check range and precision before 'v as f32')")),
    Case("float_minmax", "arith", "run", "pass", """import std/math

struct Range: lo f32, hi f64
extend(r *Range, x f32):
 r.lo min= x
 r.hi max= x as f64
levels(xs const []f32) (f32,f64):
 low f32=0.0; high=0.0
 for x in xs:
  low min= x
  high max= x as f64
 (low,high)
select(r *Range,a,b const []uint,i,j uint,x,y f64):
 r.hi min= if a[i] < b[j+1]: x else: y
main():
 neg=math.f64_from_bits(1<<63)
 r=Range{neg as f32 neg}
 extend(&r,0.0)
 extend(&r,math.nan() as f32)
 assert(math.f64_bits(r.lo as f64)==1<<63 && math.f64_bits(r.hi)==1<<63)
 xs f32[5]=[2.0,-0.5,math.nan() as f32,4.0,-0.25]
 for x in xs: extend(&r,x)
 lo,hi=levels(xs[..])
 assert(lo == -0.5 && hi == 4.0 && lo == r.lo && hi == r.hi)
 a uint[3]=[13,2,3]; b uint[3]=[2,3,4]
 select(&r,a[..],b[..],0,0,1.0,2.0)
 assert(r.hi==2.0)
 r.hi=math.f64_from_bits(0x7ff8_0000_0000_0123)
 extend(&r,8.0)
 assert(math.f64_bits(r.hi)==0x7ff8_0000_0000_0123)

""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("float_paired_minmax", "arith", "run", "pass", """import std/math

extrema<T>(xs,ys const []T,low,high T) (T,T):
 assert(xs.len==ys.len)
 for i..xs.len:
  a=xs[i]; b=ys[i]
  low min= a; low min= b
  high max= a; high max= b
 (low,high)
main():
 neg=math.f64_from_bits(1<<63)
 nan=math.f64_from_bits(0x7ff8_0000_0000_0017)
 x=[neg,nan,3.0,nan]; y=[0.0,-2.0,nan,nan]
 a,b=extrema(x[..1],y[..1],1.0,-1.0)
 assert(math.f64_bits(a)==1<<63 && math.f64_bits(b)==1<<63)
 c,d=extrema(x[..],y[..],nan,nan)
 assert(math.f64_bits(c)==math.f64_bits(nan) && math.f64_bits(d)==math.f64_bits(nan))
 u f32[3]=[nan as f32,3.0,nan as f32]
 v f32[3]=[-2.0,nan as f32,nan as f32]
 lo,hi=extrema(u[..],v[..],0.0 as f32,0.0 as f32)
 assert(lo == -2.0 && hi == 3.0)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("f32_slice_mix", "arith", "run", "pass", """mix(d []f32, a,b const []f32):
 assert(d.len == a.len && a.len == b.len)
 for i..d.len: d[i] = a[i] * 0.75 + b[i] * 0.25
scaled(d []f32, a,b const []f32, k f32):
 assert(d.len == a.len && a.len == b.len)
 for i..d.len: d[i] = k * a[i] - b[i]
main() uses panic:
 a f32[73]; b f32[73]; d f32[73]
 for i..73 { a[i] = ((i*11+19)%31) as f32; b[i] = ((i*7+3)%37) as f32 }
 for n..66:
  if !(n in 0,1,15,16,17,31,32,33,65): continue
  for i..73: d[i] = -1.0
  mix(d[3..3+n],a[1..1+n],b[2..2+n])
  for i..n: assert(d[3+i] == a[1+i]*0.75 + b[2+i]*0.25)
  assert(d[2] == -1.0 && d[3+n] == -1.0)
 // (1 + 2^-23)^2 rounds to 1 + 2^-22 before subtraction.
 for i..73 { a[i] = 1.00000011920928955078125; b[i] = 1.0000002384185791015625 }
 scaled(d[..],a[..],b[..],a[0])
 for i..73: assert(d[i] == 0.0)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("f32_pointwise", "arith", "run", "pass", """mut calls uint
step() f32 uses state:
 calls++
 calls as f32
bus(d []f32, a,b const []f32, gain f32) uses state:
 assert(d.len == a.len && a.len == b.len)
 for i..d.len: d[i] = a[i] * b[i]
 for i..d.len: d[i] *= gain
 for i..d.len: d[i] += b[i] * 0.25
 for i..d.len: d[i] = 0.5 - d[i]
 // An effectful source must still be evaluated once per element.
 for i..d.len: d[i] -= step()
side_power(d []f32, x const []f32, left,right f32):
 assert(d.len == x.len)
 for i..d.len: d[i] = left*x[i] - x[i]*right
 for i..d.len: d[i] *= d[i]
main() uses panic state:
 a f32[67]; b f32[67]; out f32[69]
 for i..67 { a[i] = (i%37) as f32; b[i] = (i%23) as f32 }
 for n in [0,3,4,7,8,15,16,17,29,32,67]:
  calls = 0
  for i..69: out[i] = 99.0
  bus(out[1..1+n],a[..n],b[..n],0.75)
  assert(calls == n && out[0] == 99.0 && out[n+1] == 99.0)
  for i..n: assert(out[i+1] == 0.5 - (a[i]*b[i]*0.75 + b[i]*0.25) - ((i+1) as f32))
  side_power(out[1..1+n],a[..n],0.75,0.25)
  assert(out[0] == 99.0 && out[n+1] == 99.0)
  for i..n: assert(out[i+1] == a[i]*a[i]*0.25)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("f32_slice_mix_overlap", "arith", "run", "pass", """add(d []f32, a,b const []f32):
 assert(d.len == a.len && a.len == b.len)
 for i..d.len: d[i] = a[i] + b[i]
large(d []f32, a,b const []f32):
 assert(d.len == 4097 && a.len == 4097 && b.len == 4097)
 for i..4097: d[i] = a[i] - b[i]
main() uses panic mem:
 x f32[4098]; y f32[4097]
 for i..4097: y[i] = 1.0
 // Each write feeds a subsequent read, including across block boundaries.
 for gap in 1..18:
  for i..67: x[i] = 0.0
  trust { add(x[gap..gap+49], x[..49], y[..49]) }
  for i..49: assert(x[gap+i] == (1+i/gap) as f32)
 for i..4098: x[i] = 9.0
 // A large immediate uses the saved range bound and a scalar tail.
 trust { large(x[..4097], x[..4097], y[..]) }
 for i..4097: assert(x[i] == 8.0)
 assert(x[4097] == 9.0)
""", selfhost_strict=True),
    Case("f32_slice_mix_short", "arith", "run", "trap:0x05", """mix(d []f32, a,b const []f32):
 for i..d.len: d[i] = a[i] * 0.75 + b[i] * 0.25
main() uses io panic:
 d f32[33]; a f32[33]; b f32[32]
 mix(d[..],a[..],b[..])
 print_u(d[32] as uint)
""", selfhost_strict=True),
]
