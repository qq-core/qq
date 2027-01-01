#!/usr/bin/env python3
"""Compare strict MIR C11 fixed arrays and shared slices with ordinary C11."""
import argparse
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from cases.mirv2_local_slices import LOCAL_DECLINES, local_slices, nested_slices, receivers
from cases.mirv2_nested_arrays import nested_arrays
from test_mirv2_c11 import REJECT, call, require_ok
from test_shared_mir import ROOT


def array_cases():
    yield from optional_indices()
    yield from slice_calls()
    yield from local_slices()
    yield from nested_slices()
    yield from receivers()
    yield from nested_arrays()
    yield "array_record_copy", """struct Box: cells i16[3], ready bool, weight f64

pick(index,value i8,weight f32) int:
 original=Box{weight=weight cells=[2,value,8] ready=true}
 saved=original.cells
 original.cells[index]+=9
 other i16[3]
 other=original.cells
 assert(saved[index]== -4&&original.ready&&original.weight==0.5)
 (other[index] as int)+(saved[2] as int)

main() int: pick(1,-4,0.5)
""", 13, 2, None, None
    yield "array_table_copies", """const KEYS i16[3]=[10,-2,44]
struct Box: data i16[3]
main() int:
 a=KEYS
 b=Box{data=KEYS}
 b.data[0]=6
 a[0]=3
 if KEYS[0]!=10||b.data[0]!=6||a[0]!=3: return 1
 a=KEYS
 if a[0]!=10: return 2
 (a[1]+b.data[2]) as int
""", 42, 1, None, None
    yield "array_lengths", """struct Box: items u16[4]

sum(first u16) int:
 source u16[2]=[first,3]
 box=Box{items=[1,2,3,4]}
 result int=0
 for i in 0..box.items.len:
  result+=box.items[i] as int
  if i<source.len: result+=source[i] as int
 result

main() int: sum(9)+("qq".len as int)
""", 24, 2, None, None
    yield "table_iteration", """const STEPS i16[5]=[-3,7,20,9,15]

score(min i16) int:
 n int=0
 for i,value in STEPS if value>min:
  if i==3: continue
  n+=value as int
 n

main() int: score(0)
""", 42, 2, None, None
    yield "array_iteration", """struct Box: items u16[4]

yes(i uint,n u16) bool: i<4 && n>2

run(first u16) int:
 box=Box{items=[first,5,7,9]}
 total int=0
 for i,value in box.items if i!=1 && yes(i,value):
  if i==0: continue
  if i==3: break
  total+=value as int
 box.items[2]=50
 for value in box.items: total+=value as int
 for _,value in [first,2]: total+=value as int
 total

main() int: run(3)
""", 79, 3, None, None
    yield "array_eager_iteration", """stop(n int) int uses panic:
 if n==0: trap()
 n

main() int uses panic:
 for value in [41,stop(0)]: return value
 0
""", 1, 2, None, 4
    yield "slice_iteration", """struct Window: values i16[6]

iterate(lo i8,hi i16) int:
 a=Window{values=[3,5,7,11,13,17]}
 sum int=0
 for i,value in a.values[lo..hi] if value!=7:
  if value==11: continue
  sum+=(i as int)*10+(value as int)
  if value==13: break
 for value in a.values[hi..]: sum+=value as int
 sum

main() int: iterate(1,6)
""", 48, 2, None, None
    window = """bound(value i8,ok bool) i8!no_bound:
 if !ok: fail no_bound
 value

iterate(lo i8,hi i8,ok bool) int!no_bound:
 a int[6]=[3,5,7,11,13,17]
 sum int=0
 for i,value in a[bound(lo,true)?..bound(hi,ok)?] if value!=7:
  sum+=(i as int)*10+value
 sum

main() int!no_bound: iterate({lo},{hi},{ok})?
"""
    for name, lo, hi, ok, status, tag, trap in (
        ("window_bounds", 1, 4, "true", 36, None, None),
        ("window_failure", -1, 6, "false", 1, "no_bound", None),
        ("window_reversed", 4, 1, "true", 1, None, 5),
        ("window_beyond", 7, 7, "true", 1, None, 5),
    ):
        yield name, window.format(lo=lo, hi=hi, ok=ok), status, 3, tag, trap
    indexed = """read(i i8) int:
 a int[257]
 a[1]=31
 a[255]=73
 {operation}

main() int: read({index})
"""
    yield "array_signed_in_range", indexed.format(operation="a[i]", index=1), 31, 2, None, None
    yield "array_signed_load", indexed.format(operation="a[i]", index=-1), 1, 2, None, 5
    yield "array_signed_store", indexed.format(operation="a[i]=99\n a[255]", index=-1), 1, 2, None, 5
    step = """struct Counts: n byte, cells i8[2]

index(i i8,ok bool) i8!bad_index:
 if !ok: fail bad_index
 i

run(i i8,ok bool) int!bad_index:
 c=Counts{{n=0 cells=[127,4]}}
 c.cells[index(i,ok)?]++
 c.n--
 if c.n!=255: return 3
 170+(c.cells[0] as int)

main() int!bad_index: run({index},{ok})?
"""
    for name, index, ok, status, tag, trap in (
        ("wrap", 0, "true", 42, None, None),
        ("error", -1, "false", 1, "bad_index", None),
        ("bounds", -1, "true", 1, None, 5),
    ):
        yield f"array_step_{name}", step.format(index=index, ok=ok), status, 3, tag, trap
    fallible = """index(i i8,ok bool) i8!bad_index:
 if !ok: fail bad_index
 i

rhs(ok bool) int!missing:
 if !ok: fail missing
 5

run(i i8,index_ok,rhs_ok bool) int!bad_index|missing:
 a int[2]=[5,11]
 a[index(i,index_ok)?]+=rhs(rhs_ok)?
 a[0]+a[1]

main() int!bad_index|missing: run({index},{index_ok},{rhs_ok})?
"""
    for name, index, index_ok, rhs_ok, status, tag, trap in (
        ("success", 1, "true", "true", 21, None, None),
        ("index_failure", 2, "false", "false", 1, "bad_index", None),
        ("bounds_first", 2, "true", "false", 1, None, 5),
        ("rhs_failure", 1, "true", "false", 1, "missing", None),
    ):
        body = fallible.format(index=index, index_ok=index_ok, rhs_ok=rhs_ok)
        yield f"array_{name}", body, status, 4, tag, trap
    yield "array_match_join", """index(i byte) byte: i

choose(k uint) int!missing:
 if k==0: fail missing
 5

run(i byte,k uint) int!missing:
 a int[257]
 a[255]=73
 a[index(i)]+=match k {1: 5 _: choose(k)?}
 a[255]

main() int!missing: run(255,1)?
""", 78, 4, None, None

    yield "slice_lengths", """struct Box: items u16[4]

start(n i8) i8: n

measure(n i8,more bool) int:
 box=Box{items=[17,19,23,29]}
 middle=box.items[start(n)..(2+((more&&n<3) as uint))].len
 prefix=box.items[..n].len
 suffix=box.items[n..].len
 (middle+prefix*2+suffix*3+box.items[..].len) as int

main() int: measure(1,true)+measure(2,false)
""", 31, 3, None, None
    sliced = """start(n i8) i8 uses panic:
 if n==-2: trap()
 n

finish(n i16) i16 uses panic:
 assert(n!=-2)
 n

read(lo i8,hi i16) int uses panic:
 a int[257]
 window_len=(a[start(lo)..finish(hi)]
  .len)
 window_len as int

main() int uses panic: read({lo},{hi})
"""
    for name, lo, hi, status, trap in (
        ("empty", 4, 4, 0, None),
        ("signed_lower", -1, 257, 1, 5),
        ("reversed", 4, 3, 1, 5),
        ("upper_past_end", 0, 258, 1, 5),
        ("lower_runs_first", -2, -2, 1, 4),
        ("upper_runs_before_check", -1, -2, 1, 1),
    ):
        yield f"slice_{name}", sliced.format(lo=lo, hi=hi), status, 4, None, trap
    fallible_bound = """finish(n uint,ok bool) uint!no_bound:
 if !ok: fail no_bound
 n

read(lo i8,hi uint,ok bool) int!no_bound:
 a int[257]
 a[lo..finish(hi,ok)?].len as int

main() int!no_bound: read({lo},{hi},{ok})?
"""
    for name, lo, hi, ok, status, tag, trap in (
        ("bound_success", 2, 4, "true", 2, None, None),
        ("bound_failure", -1, 257, "false", 1, "no_bound", None),
        ("check_after_success", 1, 258, "true", 1, None, 5),
    ):
        body = fallible_bound.format(lo=lo, hi=hi, ok=ok)
        yield f"slice_{name}", body, status, 3, tag, trap

    yield "slice_index_open_bounds", """struct Box: values i16[4]

pick(lo i8,hi i16,i i8) int:
 box=Box{values=[11,17,23,29]}
 a=box.values[lo..][i]
 b=box.values[..hi][i]
 (a as int)+(b as int)

main() int: pick(1,4,1)
""", 40, 2, None, None
    sliced_index = """choose(i i8,ok bool) i8!no_index:
 if !ok: fail no_index
 i

read(lo i8,hi i16,i i8,ok bool) int!no_index:
 a int[4]=[11,17,23,29]
 1+(a[lo..hi]
  )[choose(i,ok)?]

main() int!no_index: read({lo},{hi},{i},{ok})?
"""
    for name, lo, hi, i, ok, status, tag, trap in (
        ("index_success", 1, 4, 1, "true", 24, None, None),
        ("index_failure", 1, 3, 2, "false", 1, "no_index", None),
        ("range_first", -1, 3, 2, "false", 1, None, 5),
        ("range_end", 1, 5, 0, "true", 1, None, 5),
        ("index_at_end", 1, 3, 2, "true", 1, None, 5),
        ("index_signed", 1, 3, -1, "true", 1, None, 5),
        ("index_empty", 2, 2, 0, "true", 1, None, 5),
    ):
        body = sliced_index.format(lo=lo, hi=hi, i=i, ok=ok)
        yield f"slice_{name}", body, status, 3, tag, trap


def optional_indices():
    yield "array_optional_once", """tick(c []int) i8:
 c[0]+=1
 1

read(i i8) int:
 rows int[3][2]=[[7,11,13],[15,17,21]]
 count int[1]
 saved=rows[0]?[tick(count[..])]
 picked=rows[tick(count[..])]?[i]
 (saved??1)+count[0]+(picked??19)

main() int: read(-1)+read(2)
""", 66, 3, None, None
    yield "slice_optional_window", """fallback() int!miss: fail miss

read(a const []int,i uint) int!miss:
 x=a[1..][..2]
 if value=x?[i]: return value+(x?[0]??fallback()?)
 21

main() int!miss:
 a int[4]=[1,5,8,13]
 read(a[..],1)?+read(a[..],2)?
""", 34, 3, None, None
    source = """step(ok bool) uint!missing:
 if !ok: fail missing
 0

read(a const []int,n uint,ok bool) int!missing:
 a[..n]?[step(ok)?]??17

main() int!missing:
 a int[3]=[4,7,9]
 read(a[..],{limit},{ok})?
"""
    for name, n, ok, code, tag, trap in (
        ("empty", 0, "true", 17, None, None),
        ("error", 0, "false", 1, "missing", None),
        ("bounds", 4, "false", 1, None, 5),
    ):
        yield f"slice_optional_{name}", source.format(limit=n, ok=ok), code, 3, tag, trap


def slice_calls():
    yield "mutable_slice", """write(xs []int) int:
 xs[0]=9
 xs[0]

main() int:
 a int[2]=[5,11]
 write(a[..])
""", 9, 2, None, None
    projected = """struct Box: cells int[3], bias int

extra(ok bool) int!missing:
 if !ok: fail missing
 7

combine(a,b const *int,n int) int: *a+2*(*b)+n

read(i i8,ok bool) int!missing:
 box=Box{{cells=[5,11,19] bias=13}}
 combine(b=&box.cells[i],n=extra(ok)?,a=&box.bias)

main() int!missing: read({i},{ok})?
"""
    for name, i, ok, status, tag, trap in (
        ("resume", 1, "true", 42, None, None),
        ("error", 1, "false", 1, "missing", None),
        ("bounds_first", -1, "false", 1, None, 5),
    ):
        yield f"projected_{name}", projected.format(i=i, ok=ok), status, 4, tag, trap
    yield "forward_slices", """combine(a const []i16,p const *int,b const []i16,i uint) int:
 (a[i] as int)+*p+(b[b.len-1] as int)

relay(xs const []i16,idx uint) int:
 n=5 as int
 combine(b=xs[1..],p=&n,a=xs,i=match idx { 0 => 2, _ => 0 })

main() int:
 a i16[5]=[3,5,7,11,13]
 relay(a[1..],0)
""", 29, 3, None, None
    yield "slice_formal_iteration", """sum(a const []uint) uint:
 n=0
 for i,v in a if i>0: n+=i*v
 for j,v in a[1..]: n+=j+v
 n

main() int:
 a uint[5]=[3,5,7,11,13]
 sum(a) as int
""", 146, 2, None, None
    yield "slice_bytes", """pick(s str) int: (s[1] as int)+(s.len as int)
part(a const []byte) int: pick(a[1..3])

main() int:
 a byte[4]=[21,33,47,50]
 part(a[..])
""", 49, 3, None, None
    yield "string_equality", """score(a,b str) int:
 total=0 as int
 if a==b: total+=1
 if a[..0]==b[b.len..]: total+=2
 if a[..3]!=b[..3]: total+=4
 if a[1..]!=b[1..3]: total+=8
 if a[1..][..2]==b[1..3]: total+=16
 if a!=b: total+=32
 total

main() int:
 a byte[4]=[65,0,255,127]
 b byte[4]=[65,0,255,255]
 assert(score(a[..],b[..])==58)
 score(a[..],a[..])
""", 27, 2, None, None
    compare = """end(n uint) uint!missing:
 if n==0: fail missing
 n

score(k int,a,b str,i,n uint) int!missing:
 k+((a[i..][..2]!=b[..end(n)?]) as int)

main() int!missing:
 a byte[4]=[10,20,30,40]
 score(41,a[..],a[1..],{index},{size})?
"""
    for name, index, size, status, tag, trap in (
        ("equal", 1, 2, 41, None, None),
        ("prefix", 1, 3, 42, None, None),
        ("unequal", 0, 2, 42, None, None),
        ("left_first", 3, 0, 1, None, 5),
        ("right_error", 1, 0, 1, "missing", None),
        ("right_range", 1, 4, 1, None, 5),
    ):
        source = compare.format(index=index, size=size)
        yield f"string_{name}", source, status, 3, tag, trap
    ordered = """index(ok bool) uint!missing:
 if !ok: fail missing
 1

read(i uint,p const *int,a const []int,q,r const *int) int!short:
 if i>=a.len: fail short
 a[i]+*p+2*(*q)+3*(*r)

relay(lo i8,ok bool,x const *int) int!missing|short:
 a int[4]=[5,7,11,13]
 y int=5
 read(r=x,a=a[lo..],q=&y,i=index(ok)?,p=x)?

main() int!missing|short:
 x int=3
 relay({lo},{ok},&x)?
"""
    for name, lo, ok, status, tag, trap in (
        ("success", 1, "true", 33, None, None),
        ("index_fails", 1, "false", 1, "missing", None),
        ("callee_fails", 4, "true", 1, "short", None),
        ("range_first", -1, "false", 1, None, 5),
    ):
        yield f"slice_call_{name}", ordered.format(lo=lo, ok=ok), status, 4, tag, trap


def execute(qq, cc, work, source, flags, bodies):
    mode = "ordinary" if bodies is None else "mir"
    output = work / f"{source.stem}.{mode}.c"
    binary = output.with_suffix("")
    extra = () if bodies is None else ("--mir", "--timings")
    built = require_ok(qq, "build", *flags, *extra, "-t", "c11", "-o", output, source)
    markers = re.findall(r"^/\* MirV2 \*/$", output.read_text(encoding="utf-8"), re.M)
    timing = re.findall(rb"^mir: (\d+) functions$", built.stderr, re.M)
    expected = [] if bodies is None else [str(bodies).encode()]
    if timing != expected or len(markers) != (bodies or 0):
        raise ValueError(f"{source.name} {mode} has {len(markers)} verified bodies and timing {timing}")
    require_ok(cc, "-std=c11", "-O2", "-pedantic-errors", "-fsanitize=undefined",
               "-fno-sanitize-recover=all", output, "-lm", "-pthread", "-o", binary)
    result = call(binary)
    return result.returncode, result.stdout, result.stderr


def check_arrays(qq, cc, work, flags):
    for name, text, status, bodies, tag, trap in array_cases():
        source = work / f"{name}.qq"
        source.write_text(text, encoding="utf-8")
        ordinary = execute(qq, cc, work, source, flags, None)
        mir = execute(qq, cc, work, source, flags, bodies)
        if ordinary != mir or mir[:2] != (status, b""):
            raise ValueError(f"{name} expected status {status}, ordinary={ordinary!r}, MIR={mir!r}")
        if trap is not None:
            prefix = rf"qq trap 0x0*{trap:x}\b".encode()
            if not re.match(prefix, mir[2]):
                raise ValueError(f"{name} expected bounds trap, got {mir[2]!r}")
        else:
            expected = b"" if tag is None else f"qq error: {tag}\n".encode()
            if mir[2] != expected:
                raise ValueError(f"{name} expected stderr {expected!r}, got {mir[2]!r}")


def check_declines(qq, work, flags):
    output, receipt = work / "existing.c", work / "existing.json"
    for name, text in LOCAL_DECLINES.items():
        source = work / f"{name}.qq"
        source.write_text(text, encoding="utf-8")
        require_ok(qq, "build", *flags, "-t", "c11", "-o", work / "ordinary.c", source)
        output.write_bytes(b"original output\n")
        receipt.write_bytes(b"original receipt\n")
        declined = call(qq, "build", *flags, "--mir", "--timings", "-t", "c11", "-o", output,
                        "--receipt", receipt, source)
        intact = output.read_bytes() == b"original output\n" and receipt.read_bytes() == b"original receipt\n"
        if declined.returncode != 1 or REJECT.encode() not in declined.stderr or not intact:
            raise ValueError(f"{name} strict C11 did not decline cleanly: {declined.stderr!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--cc", default="clang")
    builds = {"checked": (), "release": ("--release",)}
    parser.add_argument("--profile", choices=builds, help="run one build profile (default: both)")
    args = parser.parse_args()
    profiles = (args.profile,) if args.profile else tuple(builds)
    with TemporaryDirectory(prefix="qq_mirv2_c11_arrays_") as name:
        work = Path(name)
        for profile in profiles:
            flags = builds[profile]
            check_arrays(args.qq.resolve(), args.cc, work, flags)
            check_declines(args.qq.resolve(), work, flags)
    print(f"Strict MIR C11 fixed arrays agree with ordinary C11 in {' and '.join(profiles)} builds")


if __name__ == "__main__":
    main()
