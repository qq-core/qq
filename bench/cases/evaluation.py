"""Compile-time folding and runtime operand evaluation."""
from . import ALL_RT_INTERP_PROFILES, Case

VIEW_ORDER = """import std/vec
import std/str

at(v *vec.Vec<uint>, i uint) ?uint: v?[i]
byte_at(v *str.Buf, i uint) ?byte: v?[i]

main() uses sync alloc mem panic:
 use v=vec.zeros<uint>(4)
 v[2]=31
 part=v[..trust { atomic_sub(&v.len,1) }]
 assert(part.len==4 && v.len==3 && part[2]==31)
 // Redirect the header while both buffers are live, then restore its owner.
 use other=vec.zeros<uint>(4)
 saved=v.ptr
 view=v[..trust { atomic_xchg(&v.ptr as *uint,other.ptr as uint) - (saved as uint) } + 3]
 ok=view.len==3 && view[2]==31 && v.ptr==other.ptr
 v.ptr=saved
 assert(ok)
 assert(at(&v,2)==31 && at(&v,3)==none)
 sample=v?[trust { atomic_sub(&v.len,1) } - 1]
 assert((sample ?? 0)==31 && v.len==2)
 assert(v?[2]==none && v?[0x1_0000_0000]==none)
 use b=str.buf_with_cap(3); b.push("qq")
 assert(byte_at(&b,1)=='q' && byte_at(&b,2)==none)
"""

CASES = [
    Case(
        "float_cast_sources", "arith", "check", "err:E116",
        """struct Pair: a,b uint
check(p *uint, v Pair, s str, cb fn()) uses mem:
 _ = p as f64
 _ = f32(v)
 _ = s as f32
 _ = f32(cb)
""", selfhost_strict=True, min_count=4,
        must_contain=("cannot cast", "to 'f64'", "to 'f32'"),
    ),
    Case(
        "float_cast_targets", "arith", "check", "err:E116",
        """check(x f32, y f64) uses mem:
 _ = x as *byte
 _ = y as fn()
""", selfhost_strict=True, min_count=2,
        must_contain=("cannot cast 'f32'", "cannot cast 'f64'"),
    ),
    Case(
        "const_integer_comparison_incompatible", "arith", "check", "err:E116",
        """const SIGNED int = -1
const UNSIGNED uint = 1
const ORDER = SIGNED < UNSIGNED
const EQUALITY = UNSIGNED == SIGNED
""", selfhost_strict=True, min_count=2, must_contain=(
            "cannot compare signed and unsigned integers 'int' and 'uint'",
            "cannot compare signed and unsigned integers 'uint' and 'int'",
        ),
    ),
    Case(
        "const_integer_comparison_widening_and_literals", "arith", "run", "pass",
        """const SIGNED i16 = -1
const UNSIGNED u8 = 255
const YES = SIGNED < UNSIGNED && UNSIGNED > SIGNED
const ALSO = SIGNED < 0 && UNSIGNED > 0 && (4 as uint) == 4
const NEG = -1
const BOTH = NEG < UNSIGNED && UNSIGNED > -1
const LIMIT = 256
const WIDE = UNSIGNED < LIMIT && LIMIT > UNSIGNED
main() uses panic: assert(YES && ALSO && BOTH && WIDE)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "const_integer_comparison_exact_overflow", "arith", "check", "err:E116",
        """const BAD = (18446744073709551615 + 1) > (0 as uint)
""", selfhost_strict=True, must_contain=("integer constant overflow in comparison",),
    ),
    Case(
        "const_integer_overflow_operands", "arith", "check", "err:E116",
        """const MAX uint = 0xffffffffffffffff
OVER = 0xffffffffffffffff + 1
STICKY = OVER * 0
const CAST_FLOAT = (-OVER) as f64
const CAST_BOOL = OVER as bool
const COMPLEMENT = ~OVER
const NOT = !OVER
const AND = OVER && 1
const OR = 0.0 || STICKY
const ADD = OVER + MAX
const DIVIDE = MAX / OVER
const SHIFT_VALUE = OVER << MAX
const SHIFT_COUNT = MAX >> OVER
const HIGH_LEFT = umulh(OVER, 1)
const HIGH_RIGHT = umulh(1, OVER)
""", selfhost_strict=True, min_count=12, must_contain=("integer constant overflow in operand",),
    ),
    Case(
        "const_integer_overflow_aggregate_operands", "arith", "check", "err:E116",
        """OVER = 0xffffffffffffffff + 1
struct Bad: data byte[(OVER >> 1) as byte]
const BAD byte[1] = [~OVER as byte]
""", selfhost_strict=True, min_count=2, must_contain=("integer constant overflow in operand",),
    ),
    Case(
        "const_integer_overflow_invalid_builtin_peer", "arith", "check", "err:E124",
        """OVER = 0xffffffffffffffff + 1
const BAD_FLOAT = umulh(OVER, 1.0)
const BAD_STRING = umulh("text", OVER)
""", selfhost_strict=True, min_count=2,
    ),
    Case(
        "const_integer_overflow_discards_needed_bits", "arith", "check", "err:E116",
        """const OVER = 0xffffffffffffffff + 2
const QUOTIENT = ((OVER + 3) / 3) as byte
const REMAINDER = (7 % OVER) as byte
const RIGHT = (OVER >> 1) as byte
const COUNT = (5 << OVER) as byte
""", selfhost_strict=True, min_count=4, must_contain=("integer constant overflow in operand",),
    ),
    Case(
        "const_integer_explicit_truncation", "arith", "run", "pass",
        """const FORWARD = OVER
const OVER = 0xffffffffffffffff + 2
const ALIAS = FORWARD as byte
const NESTED = ((OVER + 7) * 3 - 4) as byte
const SIGNED = (-OVER - 130) as i8
const LEFT = ((OVER << 4) | 7) as byte
const QUOTIENT = (OVER as uint) / 2
main() uses panic:
 assert(ALIAS == 1 && NESTED == 20 && SIGNED == 125)
 assert(LEFT == 23 && QUOTIENT == 0)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "const_integer_word_ops", "arith", "run", "pass",
        """const MIN int = -9223372036854775808
const NEG int = -1
const HI uint = 0x8000000000000000
const N i8 = -125
const D byte = 255
const Q = N / D
const R = N % D
const HIGH = HI >> 65
const END = MIN / NEG
const REST = MIN % NEG
const MIX = (11 as uint) % (-2 as int)
check(n i8, d byte) uses panic:
 assert(n / d == Q && n % d == R)
main() uses panic:
 check(N, D)
 assert(Q == 0 && R == -125 && MIX == 11)
 assert(HIGH == 0x4000000000000000 && END == MIN && REST == 0)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "const_integer_materialization_controls", "arith", "run", "pass",
        """const MAX uint = 0xffffffffffffffff
const WRAPPED = MAX + 1
const NARROW byte = (255 + 1) as byte
const HIGH = umulh(MAX, 2)
const MIXED = (MAX >> 63) + 1
const TRUTH = !(-0.0) && -1 && 1.0 && !(0.0 || 0)
const HALF f64 = 1 / 2
main() uses panic:
 assert(WRAPPED == 0 && NARROW == 0 && HIGH == 1 && MIXED == 2)
 assert(TRUTH && HALF == 0.5)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "postcondition_result_slot", "temporal", "run", "pass",
        """struct Pair: a,b uint
bump(x *uint) bool:
 *x+=1
 true
implicit(x uint) uint ens bump(&ret): x
explicit(x uint) uint!bad ens bump(&ret):
 x>0 else bad
 return x
pair(x uint) Pair ens bump(&ret.a):
 if x==0: return Pair{a=x b=7}
 Pair{a=x b=9}
main() uses panic:
 assert(implicit(4)==5)
 assert((explicit(4) !bad: 0)==5)
 assert((explicit(0) !bad: 77)==77)
 assert(pair(0)==Pair{a=1 b=7})
 assert(pair(4)==Pair{a=5 b=9})
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "optional_postcondition_slot", "temporal", "run", "pass",
        """struct Pair: a,b uint
fill(p *?Pair) bool:
 if *p==none: *p=Pair{a=7 b=8}
 true
wrap(x ?uint) ?Pair ens fill(&ret):
 n=x?
 Pair{a=n b=n+1}
main() uses panic:
 assert((wrap(3) ?? Pair{})==Pair{a=3 b=4})
 assert((wrap(none) ?? Pair{})==Pair{a=7 b=8})
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "optional_postcondition_exit", "temporal", "run", "trap:0x03",
        """wrap(x ?uint, n uint) ?uint ens n>0:
 if x?==1: n++
 n=1
 x
main(): _=wrap(none,0)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "postcondition_scope_before_defer", "temporal", "run", "pass",
        """stamp(out *uint, digit uint) bool:
 *out=*out*10+digit
 true
checked_stamp(out *uint, digit uint, reject bool) bool!stop:
 _=stamp(out,digit)
 if reject: fail stop
 true
read(out *uint, seed uint, probe ?uint, reject bool) uint!stop ens checked_stamp(out,seen,reject)?:
 defer: _=stamp(out,3)
 seen=seed
 if seen=probe:
  defer: _=stamp(out,seen)
  return seen
 seen
main() uses panic:
 order uint=0
 assert((read(&order,5,7,false) !stop: 99)==7 && order==573)
 order=0
 assert((read(&order,5,7,true) !stop: 99)==99 && order==573)
 order=0
 assert((read(&order,5,none,false) !stop: 99)==5 && order==53)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "postcondition_default_exit", "temporal", "run", "pass",
        """stamp(out *uint, digit uint) bool:
 *out=*out*10+digit
 true
read(out *uint, selector uint, seed uint) uint ens stamp(out,digit):
 defer: _=stamp(out,3)
 digit=seed
 match selector:
  1: 9
main() uses panic:
 matched uint=0
 defaulted uint=0
 assert(read(&matched,1,5)==9 && matched==53)
 assert(read(&defaulted,2,5)==0 && defaulted==53)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "postcondition_nested_tail_scope", "temporal", "run", "pass",
        """stamp(out *uint, digit uint) bool:
 *out=*out*10+digit
 true
read(out *uint, selector uint, seed uint) uint ens stamp(out,digit):
 defer: _=stamp(out,3)
 digit=seed
 if selector<4:
  defer: _=stamp(out,4)
  match selector:
   1: 9
   3: return 7
 else:
  6
main() uses panic:
 matched uint=0
 defaulted uint=0
 explicit uint=0
 assert(read(&matched,1,5)==9 && matched==453)
 assert(read(&defaulted,2,5)==0 && defaulted==453)
 assert(read(&explicit,3,5)==7 && explicit==543)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "optional_postcondition_shadowed_exit", "temporal", "run", "pass",
        """record(out *uint, value uint) bool:
 *out=value
 true
pick(out *uint, value uint, candidate ?uint) ?uint ens record(out,value):
 if value=candidate: return none
 return none
main() uses panic:
 first uint=0
 second uint=0
 _=pick(&first,5,7)
 _=pick(&second,5,none)
 assert(first==5 && second==5)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "checked_index_raw_pointer", "spatial", "check", "err:E116",
        "read(p *byte, i uint) ?byte uses mem: p?[i]\n",
        must_contain=("checked indexing requires a length",), selfhost_strict=True,
    ),
    Case(
        "checked_index_undefined_base", "spatial", "check", "err:E108",
        "read() byte: missing?[0]\n",
        must_contain=("undefined identifier 'missing'",), selfhost_strict=True,
    ),
    Case(
        "view_evaluation_order", "spatial", "run", "pass", VIEW_ORDER,
        profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "slice_evaluation_order", "spatial", "run", "pass",
        """packed struct Row: tag byte, data uint[3]
source(t *uint, stop uint=0) str!done:
 *t=(*t)*10+1
 stop!=1 else done
 "abcd"
edge(t *uint,k,stop uint) uint!done:
 *t=(*t)*10+k
 stop!=k else done
 k
cut(t *uint, stop uint) str!done:
 (source(t,stop)?)[(edge(t,2,stop)?)..edge(t,3,stop)?]
main()!done:
 t=0
 assert(cut(&t,0)?=="c" && t==123)
 for k in 1..4:
  t=0
  _=cut(&t,k) !done {
   assert(t==[1,12,123][k-1])
   continue
  }
  assert(false)
 t=0
 assert((source(&t)?)[(edge(&t,2,0)?)..]=="cd" && t==12)
 t=0
 assert((source(&t)?)[..edge(&t,3,0)?]=="abc" && t==13)
 t=1
 assert("abcd"[t..edge(&t,3,0)?]=="bc" && t==13)
 rows byte[3][3]
 rows[0][0]='a'
 rows[2][0]='b'
 t=0
 assert(rows[t][..edge(&t,2,0)?][0]=='a' && t==2)
 t=0
 rows[t][edge(&t,2,0)?]='x'
 assert(rows[0][2]=='x' && rows[2][2]==0 && t==2)
 t=0
 assert(rows[t][edge(&t,2,0)?]=='x' && t==2)
 t=0
 assert(t==0 || rows[(1/t)&1][(2/t)&1]==0)
 r Row
 r.data[t]=edge(&t,2,0)?
 assert(r.data[0]==2 && r.data[2]==0 && t==2)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "call_explicit_receiver", "temporal", "run", "pass",
        """import std/vec
struct Box: ids vec.Vec<uint>, seq uint
bump(b *Box) uint { b.seq++; b.seq }
put(b *Box,n uint): b.seq+=n
Box.next() uint { seq++; seq }
Box.add(n uint): seq+=n
Box.run() uses alloc:
 put(self,bump(self))
 put(self,self.next())
 self.add(bump(self))
 self.ids.push(bump(self))
main() uses alloc:
 b=Box{ids=vec.new<uint>()}
 b.run()
 assert(b.seq==15 && b.ids[0]==15)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case("d1_array_owners_self_copy", "temporal", "run", "pass",
         """import std/str

struct Reader: text str
Reader.make() str.Buf uses alloc: str.buf_from(text)
Reader.read(parts const []str,n uint) bool: parts[0]==text&&n==text.len
Reader.check() bool uses alloc: self.read(n=5,parts=[self.make()])

main() uses alloc:
 reader=Reader{"hello"}
 assert(reader.check())
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("d1_array_owners_self_retain", "temporal", "check", "err:E122",
         """import std/str

struct Reader: text str
Reader.save(parts const []str,n uint):
 assert(n==5)
 text=parts[0]
Reader.check() uses alloc: self.save(n=5,parts=[str.buf_from("hello")])

main() uses alloc:
 reader=Reader{""}
 reader.check()
""", selfhost_strict=True),
    Case(
        "call_copied_scalar", "temporal", "run", "pass",
        """mut g uint=3
bump(p *uint) uint { *p+=1; *p }
take(p *uint,n uint): *p+=n
main() uses state:
 x=g
 take(&x,bump(&x))
 assert(x==8 && g==3)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "deref_after_block", "arith", "run", "pass",
        """guard(ok bool) !bad:
 ok else bad
get() uint!bad: fail bad
scale(n uint) uint: n
write(out *uint,ok bool) !bad:
 guard(ok) !_:
  fail bad
 *out=6
 delta=if ok:
  2
 else:
  3
 *out+=delta
main():
 n=0
 write(&n,false) !bad: assert(n==0)
 write(&n,true) !bad: assert(false)
 x=get() !bad:
  3
 *scale(n=14)
 assert(n==8 && x==42)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "format_eq", "arith", "run", "pass",
        """step(p *uint) uint { *p+=1; *p }
eq(a,b str) bool: false
gate(ok bool) uint!bad { ok else bad; 9 }
pair(ok bool) bool!bad uses alloc: f"{9}"==f"{gate(ok)?}"
check(str str) uses alloc panic:
 assert(str==f"{str}" && f"{str}"==str)
 assert(f"{str}!"!=str && str!=f"{str}!")
main() uses alloc panic:
 check("ok"); check(""); check("λ\\x00x")
 i=0
 assert(f"{step(&i)}2"==f"1{step(&i)}" && i==2)
 assert(f"{step(&i)}"==f"{3}" && i==3)
 assert(i==3 || f"{step(&i)}"=="4")
 assert(i==3)
 a=pair(true) !bad: false
 b=pair(false) !bad: false
 assert(a && !b)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "aggregate_operand_order", "arith", "run", "pass",
        """struct Item: x uint
step(p *uint) uint { *p+=1; *p }
show(a Item,n uint) uint: 10*a.x+n
code(a Item,m uint,b Item,n uint) uint: 1000*a.x+100*m+10*b.x+n
main():
 a=Item{2}
 assert(code(a,step(&a.x),a,step(&a.x))==2334)
 a=Item{2}
 assert(code(b=a,n=step(&a.x),a=a,m=step(&a.x))==3423)
 a=Item{2}
 f=show
 assert(f(a,1+step(&a.x))==24)
 a=Item{2}
 assert(show(a,if a.x==2 { a.x=8; 1 } else: 0)==21)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "call_operand_order", "arith", "run", "pass",
        """struct Point: x uint
Point.pair(n uint) uint: x*10+n
pair(a,b uint) uint: a*10+b
step(p *uint) uint { *p+=1; 4 }
main():
 x=4
 assert(align_up(x,step(&x))==4 && x==5)
 x=4
 assert(pair(b=align_up(x,step(&x)),a=x)==54)
 x=4
 assert(pair(x,step(&x))==44 && x==5)
 ps=[Point{2},Point{9}]
 i=0
 assert(ps[i].pair(n=step(&i))==24 && i==1)
 assert(ps[i].pair(4)==94)
 p=Point{2}
 assert(p.pair(step(&i))==24 && i==2)
 q=Point{9}
 ptrs=[&p,&q]
 i=0
 assert(ptrs[i].pair(step(&i))==24 && i==1)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "builtin_operand_order", "arith", "run", "pass",
        """bump(p *uint) uint { *p+=1; 0 }
main() uses io panic:
 paths=["one.txt","two.txt"]
 i=0
 fd=open_fd(paths[i],0,bump(&i))
 assert(i==1 && file_size(fd)==1 && close_fd(fd)==0)
 i=0
 fd=open_fd(paths[i],bump(&i),0)
 assert(i==1 && file_size(fd)==1 && close_fd(fd)==0)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
        extra_files=(("one.txt", "a"), ("two.txt", "bb")),
    ),
]


def _const_enum_cast_case(name, code, expected, **kwargs):
    return Case("const_" + name, "arith", "check", expected, code + "\n", selfhost_strict=True, **kwargs)


def _const_enum_casts():
    prefix = "enum Axis: Left,Right\nenum Other: Left,Right\n"
    hint = ("use a named enum variant in this constant expression",)
    for name, value in (("integer", "1"), ("float", "1.0"), ("bool", "true"), ("other_enum", "Other.Right")):
        yield _const_enum_cast_case("enum_cast_" + name, prefix + f"const X={value} as Axis",
                     "err:E116", must_contain=hint)
    yield _const_enum_cast_case("enum_cast_array", prefix + "const X uint[1]=[(1 as Axis) as uint]", "err:E116",
                 must_contain=hint)
    yield _const_enum_cast_case("enum_cast_round_trip", prefix + "const X=(1 as Axis) as uint", "err:E116",
                 must_contain=hint)
    tagged = ("fieldless enum", "'Token' has payload variants")
    yield _const_enum_cast_case("tagged_enum_cast", """import std/str
enum Token: Empty, Text(str.Buf)
const N = Token.Empty as uint""", "err:E116", must_contain=tagged)
    yield _const_enum_cast_case("tagged_enum_compare", """import token
const SAME = token.Token.Empty == token.Token.Empty""", "err:E116", must_contain=tagged,
        must_not_contain_re=r"(?s)E116.*E116",
        extra_files=(("token.qq", "enum Token: Number(uint), Empty\n"),))
    owning = ("owning enum 'Token'", "close()")
    yield _const_enum_cast_case("owning_enum", """enum Token: Ready, Busy
const T = Token.Ready
const N = Token.Busy as uint
Token.close(): _ = 0""", "err:E116", min_count=2, must_contain=owning)
    yield _const_enum_cast_case("owning_enum_import", """import token
const ARR uint[1] = [token.Token.Busy as uint]""", "err:E116", must_contain=owning,
        extra_files=(("token.qq", "enum Token: Ready, Busy\nToken.close(): _ = 0\n"),))
    yield Case("const_enum_cast_observation", "arith", "run", "pass", prefix + """const X=Axis.Right
const SAME=X as Axis
const N=SAME as uint
const F=SAME as f64
const B=SAME as bool
main():
 assert(SAME==Axis.Right && N==1 && F==1.0 && B)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True)


CASES.extend(_const_enum_casts())
