"""Named scalar slice cases for the strict MIR C11 comparison."""

def local_slices():
    yield "saved_slice_bounds", """struct Box: values i16[5]

read(i uint) int:
 box=Box{values=[5,7,11,13,17]}
 lo uint=1
 hi uint=4
 window=box.values[lo..hi]
 alias=window
 lo=0
 hi=5
 if i==2: assert(alias.len==3)
 (alias[i] as int)+((window.len+lo+hi) as int)

main() int: read(2)
""", 21, 2, None, None

    yield "slice_local_iteration", """run(k uint) int:
 a int[5]=[3,5,7,11,13]
 total int=0
 for i in 0..k:
  window=a[i..i+3]
  for j,value in window if j!=1:
   if i==1&&j==0: continue
   total+=(j as int)*2+value
  if i==2: total+=window[0]
 total

main() int: run(3)
""", 60, 2, None, None

    yield "slice_local_shadow", """run(k uint) int:
 first int[3]=[5,7,11]
 second int[3]=[13,17,19]
 window=first[1..]
 sum int=0
 if k!=0:
  window const []int=second[..2]
  sum=window[1]
 _=window.len
 sum+window[0]

main() int: run(1)
""", 24, 2, None, None

    prefix = "x" * 4095
    yield "slice_long_literal", rf"""const A="{prefix}\0*"
const B="{prefix}\0!"
pick(s str,i uint) int:
 tail=s[i..]
 (tail[1] as int)+(B[i+1] as int)-(tail[0] as int)
main() int: pick(A,4095)
""", 75, 2, None, None

    yield "slice_local_formal", """take(a str,b const []byte,n uint) int:
 (a[n] as int)+(b[b.len-1] as int)

relay(source const []byte,word str,n uint) int:
 original=source
 part=word[1..]
 copy=part
 take(b=original,a=copy,n=match n { 0 => 1, _ => 0 })

main() int:
 codes byte[4]=[3,5,7,11]
 word=codes[..3]
 relay(codes[1..],word,0)
""", 18, 3, None, None

    yield "whole_loop", """total(xs const []int) int:
 rest=xs
 acc int=0
 while rest.len!=0:
  acc+=rest[0]
  rest=rest[1..]
 acc

main() int:
 a int[3]=[3,7,13]
 total(a[..])+total(a[..0])
""", 23, 2, None, None

    yield "whole_branch", """read(xs const []int,take bool) int:
 v const []int=xs
 before=v
 if take: v=v[1..]
 v[0]+before[0]+(v.len as int)

main() int:
 a int[3]=[3,7,13]
 read(a[..],false)+2*read(a[..],true)
""", 33, 2, None, None

    yield "whole_alias_write", """write(xs []int) int:
 original=xs
 v=original
 v=v[1..]
 v[0]+=5
 v=xs
 v[0]+=7
 v.len as int

main() int:
 a int[3]=[3,7,13]
 write(a[..])+a[0]*2+a[1]
""", 35, 2, None, None

    yield "whole_empty_end", """read(xs const []int) int:
 v=xs
 v=v[v.len..]
 v[0]

main() int:
 a int[3]=[3,7,13]
 read(a[..])
""", 1, 2, None, 5

    yield "whole_nested_arm","""read(xs const []int,key int) int:
 n int=match key {
  0 => 20,
  _ => {
   tail=xs
   (match key {
    1 => {
     tail=tail[1..]
     tail[0]
    },
    _ => tail[0]
   })
  }
 }
 n

main() int:
 a int[3]=[3,7,13]
 read(a[..],1)+read(a[..],2)
""", 10, 2, None, None

    yield "slice_local_whole_array", """read(n int) int:
 a int[3]=[n,7,11]
 window const []int=a
 if n==5: assert(window.len==3)
 window[2]+window[0]

main() int: read(5)
""", 16, 2, None, None

    yield "written_slice", """main() int:
 a int[3]=[5,7,11]
 window=a[1..]
 window[0]=13
 window[0]+a[1]
""", 26, 1, None, None

    written = """write(i,lo,j uint) int:
 a int[4][2]=[[2,3,5,7],[11,13,17,19]]
 window=a[i][lo..][1..]
 i=0
 lo=0
 if i==lo: window[j]+=6
 a[1][2]*2+a[0][1]

main() int: write(1,1,{index})
"""
    yield "written_nested_slice", written.format(index=0), 49, 2, None, None
    yield "written_slice_end", written.format(index=2), 1, 2, None, 5

    indexed = """bound(n i8,ok bool) i8!no_bound:
 if !ok: fail no_bound
 n

index(n i8,ok bool) i8!no_index:
 if !ok: fail no_index
 n

take(xs const []int,i i8) int!short:
 if xs.len==0: fail short
 xs[i]

read(lo i8,hi i8,b_ok,i_ok bool,idx i8,forward bool) int!no_bound|no_index|short:
 a int[5]=[5,7,11,13,17]
 part=a[bound(lo,true)?..bound(hi,b_ok)?]
 if forward: return take(part,index(idx,i_ok)?)?
 part[index(idx,i_ok)?]+(part.len as int)

main() int!no_bound|no_index|short: read({lo},{hi},{b_ok},{i_ok},{idx},{forward})?
"""
    for name, lo, hi, b_ok, i_ok, idx, forward, status, tag, trap in (
        ("read_after_invoke", 1, 4, "true", "true", 2, "false", 16, None, None),
        ("arg_after_invoke", 2, 5, "true", "true", 1, "true", 13, None, None),
        ("bound_fails", -1, 3, "false", "false", 0, "true", 1, "no_bound", None),
        ("initializer_traps", 4, 3, "true", "false", 0, "true", 1, None, 5),
        ("index_fails", 1, 4, "true", "false", -1, "false", 1, "no_index", None),
        ("relative_index_traps", 1, 4, "true", "true", 3, "false", 1, None, 5),
        ("empty_one_past", 5, 5, "true", "true", 0, "true", 1, "short", None),
    ):
        source = indexed.format(lo=lo, hi=hi, b_ok=b_ok, i_ok=i_ok, idx=idx, forward=forward)
        yield f"slice_local_{name}", source, status, 5, tag, trap

    yield "slice_local_second_index_traps", """read(a const []int,i uint) int:
 window=a[1..4]
 if i>0: assert(window.len==3)
 first=window[0]
 first+window[i]

main() int:
 a int[5]=[3,5,7,11,13]
 read(a[..],3)
""", 1, 2, None, 5

    yield "slice_local_unused_traps", """read(lo i8) int:
 a int[2]
 window=a[lo..1]
 if lo<0: return window.len as int
 19

main() int: read(2)
""", 1, 2, None, 5

    yield "rebound_slice", """main() int:
 a int[3]=[5,7,11]
 window const []int=a[0..1]
 window=a[1..3]
 window[1]
""", 11, 1, None, None

    yield "rebound_branch", """step(xs const []int,change bool) int:
 v=xs[0..1]
 old=v
 if change: v=xs[1..3]
 v[0]+old[0]+(v.len as int)

main() int:
 a int[3]=[7,13,23]
 step(a[..],false)+2*step(a[..],true)
""", 59, 2, None, None

    yield "rebound_loop", """step(xs const []int) int:
 v=xs[..]
 sum int=0
 while v.len!=0:
  sum+=v[0]
  v=v[1..]
 sum

main() int:
 a int[3]=[7,13,23]
 step(a[..])
""", 43, 2, None, None

    yield "rebound_mutable", """write(xs []int) int:
 v=xs[..]
 v=v[1..]
 v[0]+=3
 v=xs
 v[0]+=5
 v.len as int

main() int:
 a int[3]=[7,13,23]
 n=write(a[..])
 n+2*a[0]+a[1]
""", 43, 2, None, None

    yield "rebound_projection", """read(i uint) int:
 rows int[3][2]=[[3,5,7],[11,13,17]]
 v=rows[i][..]
 i=1
 if i==1: v=v[1..]
 v[0]+v[1]

main() int: read(0)
""", 12, 2, None, None

    yield "rebound_unused", """step(xs const []int,n uint) int:
 v=xs[1..]
 v=v[..n]
 0

main() int:
 a int[3]
 step(a[..],3)
""", 1, 2, None, 5


LOCAL_DECLINES = {
    "rebound_root": """main() int:
 a int[3]=[5,7,11]
 b int[3]=[13,17,19]
 window const []int=a[0..1]
 window=b[1..3]
 window[1]
""",
    "rebound_row": """main() int:
 a int[3][2]=[[5,7,11],[13,17,19]]
 window const []int=a[0][0..1]
 window=a[1][1..3]
 window[1]
""",
    "rebound_field": """struct Pair: a int[2], b int[2]

main() int:
 x=Pair{a=[5,7] b=[11,13]}
 v=x.a[..]
 v=x.b[1..]
 v[0]
""",
    "escaping_local": """keep(a const []int) const []int:
 window=a
 window

main() int:
 a int[3]=[5,7,11]
 keep(a[..])[0]
""",
}


def nested_slices():
    yield "nested_slice_iteration", """struct Box: values int[7]

take(xs const []int,i uint) int: xs[i]

run(n uint) int:
 box=Box{values=[3,5,7,11,13,17,19]}
 lo=n
 outer=box.values[lo..6]
 inner=outer[1..5][1..]
 eager=inner[0]+take(inner[1..],0)
 lo=0
 if n==1: assert(inner.len==3)
 total int=0
 for i,value in inner[..2]: total+=(i as int)+value
 eager+total+inner[2]+(lo as int)

main() int: run(1)
""", 66, 3, None, None

    yield "nested_formal_view", """take(xs str,i int) int:
 (xs[i] as int)+(xs.len as int)

relay(xs str,n int) int:
 a=xs[1..]
 b=a[..][1..]
 direct=take(a[1..][1..],0)
 resumed=take(xs=b[1..],i=match n { 0 => 1, _ => 0 })
 direct+resumed

main() int:
 codes byte[6]=[3,5,7,11,13,17]
 relay(codes[..],0)
""", 30, 3, None, None

    nested = """bound(n i8,ok bool) i8!missing:
 if !ok: fail missing
 n

index(n i8,ok bool) i8!bad_index:
 if !ok: fail bad_index
 n

read(a const []int,lo,hi i8,ok,idx_ok bool,idx i8) int!missing|bad_index:
 a[lo..4][bound(1,ok)?..hi][index(idx,idx_ok)?]

main() int!missing|bad_index:
 a int[8]=[3,5,7,11,13,17,19,23]
 read(a[..],{lo},{hi},{ok},{idx_ok},{idx})?
"""
    for name, lo, hi, ok, idx_ok, idx, status, tag, trap in (
        ("resumed", 1, 3, "true", "true", 1, 11, None, None),
        ("parent_first", -1, 3, "false", "false", 0, 1, None, 5),
        ("bound_first", 1, 4, "false", "false", 0, 1, "missing", None),
        ("relative_limit", 1, 4, "true", "false", 0, 1, None, 5),
        ("index_failure", 1, 3, "true", "false", 0, 1, "bad_index", None),
        ("relative_index", 1, 3, "true", "true", 2, 1, None, 5),
    ):
        body = nested.format(lo=lo, hi=hi, ok=ok, idx_ok=idx_ok, idx=idx)
        yield f"nested_slice_{name}", body, status, 4, tag, trap

    yield "nested_empty_formal", """take(xs const []i16) uint: xs.len

last(xs const []i16,n uint) uint:
 outer=xs[1..]
 empty=outer[n..]
 take(empty[..][..])

main() int:
 a i16[4]=[3,5,7,11]
 19+(last(a[..],3) as int)
""", 19, 3, None, None


def receivers():
    eager = """struct Box: items int[4]

stop(n int) int uses panic:
 if n==0: trap()
 n

main() int uses panic: Box{items=[3,4,6,stop(0)]}.items%s
"""
    for name, suffix in (("length", ".len as int"), ("slice_length", "[1..3].len as int"), ("index", "[0]")):
        yield f"effectful_{name}", eager % suffix, 1, 2, None, 4

    yield "temporary_slice_index", """struct Box: values int[4]
struct Row: box Box

main() int: Row{box=Box{values=[11,17,23,29]}}.box.values[1..4][1]
""", 23, 1, None, None

    bound = """struct Box: values int[4]

first(ok bool) int!receiver:
 if !ok: fail receiver
 3

at(i i8,ok bool) i8!index:
 if !ok: fail index
 i

read(lo i8,ok,idx bool) int!receiver|index:
 5+Box{values=[first(ok)?,7,11,13]}.values[lo..][1..][at(0,idx)?]

main() int!receiver|index: read(%d,%s,%s)?
"""
    for name, lo, ok, idx, status, tag, trap in (
        ("resumed", 1, "true", "true", 16, None, None),
        ("receiver_first", -1, "false", "false", 1, "receiver", None),
        ("bounds_first", -1, "true", "false", 1, None, 5),
        ("index_next", 1, "true", "false", 1, "index", None),
    ):
        yield f"temporary_{name}", bound % (lo, ok, idx), status, 4, tag, trap

    yield "temporary_iteration", """struct Box: values int[4]

run(k int) int:
 sum int=0
 for v in Box{values=[3,5,7,11]}.values[1..][1..]: sum+=v
 sum+Box{values=[13,17,19,23]}.values[match k { 1 => 0, _ => 1 }]

main() int: run(2)
""", 35, 2, None, None

    yield "temporary_call", """struct Pair: left,right int
struct Box: data int[3]

take(a,b const []int,i uint) int: a[i]+b[i]

run(k int) int:
 first=Pair{left=3 right=13}.right
 second=take(Box{data=[3,5,7]}.data[1..],Box{data=[11,13,17]}.data[..],match k { 1 => 0, _ => 1 })
 if k>0 && [3,5,7][match k { 1 => 0, _ => 1 }]==5: return first+second
 0

main() int: run(2)
""", 33, 3, None, None
