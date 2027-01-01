#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check RV64 frame restoration, float spills, masked offsets and incoming pointers."""

import argparse
import os
from pathlib import Path
import struct
import subprocess
import tempfile

from direct_host import direct_runner
from verify_output import parse_elf64_text
from verify_receipts import build_probe, build_receipt

ROOT = Path(__file__).resolve().parents[1]
TARGET = "riscv64-linux"
SOURCE = """\
import std/mem
import std/io
struct Zero:
exchange<T>(dst *T,val T) T:
 if T.size==0: return val
 trust:
  slot=dst as *mem.Uninit<T>
  old=slot.take()
  slot.write(val)
  old
main() uses io:
 a=Zero{}
 _=exchange(&a,Zero{})
 print_u(931)
"""

# A call between float spills and a global write must preserve the distinction
# between array elements and pointers into the frame.
SPILLS = """\
mut seen=0

add(x,y {ty}) uses io state:
 a {ty}[{count}]
 a[0]=x
 a[0]+=y
 a[1]=x
 a[1]*=y
 print_u(a[0] as uint)
 seen++
 print_u(a[1] as uint)

main() uses io state:
 add(args_len() as {ty},3.0)
 print_u(seen)
"""


# The second record reuses the pointer word for a bool and padding.
# For packed rows the tail padding belongs to the argument slot.
# The array puts both record temporaries beyond a signed 12-bit frame offset.
WIDE_RECORD = """\
struct Ref: tag uint,space uint[{count}],p const *uint
{layout}struct Row: gap uint[{count}],value uint,flag bool
read(r Ref) uint: r.tag+*r.p
accept(r Row) bool: r.flag&&r.value==42&&r.gap[0]==0
fill(dst *str):
 pad uint[512]
 pad[0]=40
 pad[511]=17
 n=read(Ref{{tag=2 p=&pad[0]}})
 if accept(Row{{value=n flag=n==42}})&&pad[511]==17: *dst="ok"
main() uses io:
 out=""
 fill(&out)
 print_u(out.len)
"""

# A previous pointer shares a word with the narrow fields or the array.
WIDE_TUPLE = """\
struct Ref: p const *uint,tag uint
struct Row: flag bool,value word
read(r Ref) uint: *r.p+r.tag
accept(r Row) bool: r.flag&&r.value==42
{pair}
fill(dst *str):
 v=40
 n=read(Ref{{&v,2}})
 {bindings},next=pair(n)
 if accept(Row{{{fields}}})&&next==43: *dst="ok"
main() uses io:
 out=""
 fill(&out)
 print_u(out.len)
"""

NARROW_FIELDS = """\
pair(n uint) (uint[8],bool,word,uint):
 a uint[8]
 (a,n==42,n as word,n+1)"""

ARRAY_FIELD = """\
pair(n uint) (uint[7],byte[{size}],uint):
 a uint[7]
 b byte[{size}]
 b[{last}]=n as byte
 (a,b,n+1)"""

# The rate pointers and the two-word totals use different fields of checked arrays.
INDEXED_PAIR = """\
struct Job: cost word,rate const *uint
struct Pair: total,count uint

count(n word,rate const *uint) Pair:
 sum=0
 for i..n: sum+=*rate
 Pair{sum,n as uint}

run(n uint) uint:
 a=2
 b=3
 jobs=[Job{4,&a},Job{5,&b}]
 stack Pair[48]
 for i..n:
  x=count(jobs[i].cost,jobs[i].rate)
  stack[i]=x
 stack[n-1].total+stack[0].count

main() uses io:
 print_u(run(os.argc()+1))
"""

# An outer backedge joins the bounded slice loop with the next array initialization.
COUNTDOWN = """\
struct Pair: total,count uint

other(p const *Pair) Pair:
 sum=0
 for i..p.count: sum+=p.total
 Pair{sum,p.count}

apply(sum *Pair,p,q Pair):
 for i..p.count: sum.total+=p.total+q.total

run(n uint,out *Pair,src const *Pair,sum *Pair):
 for j..2:
  stack Pair[CAPACITY]
  for i..n: stack[i]=INITIALIZER
  for item in stack[..n]: apply(sum,item,other(src))
 out.total=sum.total

main() uses io:
 out Pair
 src=Pair{1,2}
 sum Pair
 for n in [0,1,os.argc()+1,8]:
  sum=Pair{}
  run(n,&out,&src,&sum)
  print_u(out.total)
"""

# The middle word replaces a pointer in reverse field order. The outer bytes must survive.
SPLIT_WORD = """\
packed struct Inner: left byte[7],a byte,b byte,c u16,d u32,right byte[7]
packed struct Row: head byte,part Inner,tail byte
struct Ref: tag uint,p const *uint,rest uint
read(r Ref) uint: r.tag+*r.p
accept(r Row) bool:
 p=r.part
 r.head==37&&r.tail==41&&p.a==42&&p.b==5&&p.c==6&&p.d==7&&p.left[6]==0&&p.right[0]==0
fill(dst *str):
 pad uint[512]
 pad[0]=40
 pad[511]=17
 side byte[7]
 n=read(Ref{tag=2 p=&pad[0]})
 if accept(Row{tail=41 head=37 part=Inner{right=side d=7 c=6 b=5 a=n as byte left=side}})&&pad[511]==17: *dst="ok"
main() uses io:
 out=""
 fill(&out)
 print_u(out.len)
"""


# The 9-byte copy splits a local pointer across two words. The call can
# make its result uncertain without changing the original output address.
PACKED = """\
packed struct Record: tag byte,p {ty}const *byte
read(item Record) bool: {read}
apply(out *bool):
 b byte=5
 {body}
 *out=value
main() uses io:
 result=false
 apply(&result)
 print_u(if result: 1 else: 0)
"""


# OR can advance the pointer by at most one extra word regardless of the array's alignment.
MASKED = """\
write(tag uint) uses io mem:
 b uint[8]
 trust:
  p=b.ptr
  c=({expr}) as *uint
  c[0]=42
 print_u(b[1]+b[2])

main() uses io mem:
 write(0)
 write(8)
"""


# Eleven live integers compete with the hidden result address across a packed call.
# Evaluate both return expressions before the two cleanups and copy each pair afterward.
PAIR = """\
mut marks=0
struct Step: id uint
Step.close() uses state: marks=marks*10+id
packed struct Record: tag byte,p const *byte
read(item Record) bool: *item.p==5
pair(text str,n0,n1,n2,n3,n4,n5,n6,n7,n8,n9,n10 uint) (bool,bool) uses state:
 use one=Step{1}
 use two=Step{2}
 b byte=5
 value=read(Record{p=&b})
 if text.len+n0+n1+n2+n3+n4+n5+n6+n7+n8+n9+n10==67: return (value,marks==0)
 (!value,marks==21)
main() uses io state:
 x,y=pair("X",1,2,3,4,5,6,7,8,9,10,11)
 print_u((x as uint)*10+(y as uint))
 a,b=pair("XY",1,2,3,4,5,6,7,8,9,10,11)
 print_u((a as uint)*10+(b as uint))
 print_u(marks)
"""


# Unwrapping the string spills a frame address into the next boolean catch slot.
CATCH = """\
struct Stats: total,bad uint
accept(n uint) bool!zero:
 if n==0: fail zero
 true
Stats.count(row ?str):
 text=row else return
 total++
 ok=accept(text.len) !_: false
 if !ok: bad+=total
main() uses io:
 s=Stats{}
 s.count("")
 s.count("x")
 print_u(s.total)
 print_u(s.bad)
"""


# The call reads the previous pair while its result reuses an earlier pointer spill.
# A vector element then holds the final pair's address until both fields are read.
REASSIGN = """\
struct Pair: first,second uint
struct Ref: p const *uint,tag uint

read(r Ref) uint: *r.p+r.tag

advance(p Pair,n uint) Pair:
 total=p.second
 for i..n: total+=p.first
 Pair{p.second,total}

run(out *Pair,n uint):
 one=1
 p=Pair{2,3}
 for i..n:
  step=read(Ref{&one,0})
  p=advance(p,step)
 *out=p

main() uses io alloc:
 empty Pair
 p Pair
 use items=vec.with_cap<const *Pair>(1)
 items.push(&empty)
 run(&p,os.argc()+1)
 items[0]=&p
 print_u(items[0].first)
 print_u(items[0].second)
"""


# The same indexed field receives a call result, a fallback result or a partial-word copy.
FIELD = """\
struct Pair: index,value SIZE
struct Row: rec Pair
struct Ref: p const *uint,tag uint
read(r Ref) uint: *r.p+r.tag
pair(n uint) Pair: Pair{0,n as SIZE}
missing() ?Pair: none

fill(rows []Row,out []uint):
 local=Pair{0,42}
 n=local.value as uint
 v=read(Ref{&n,0})
 rows[0].rec=VALUE
 assert(rows[0].rec.value as uint==v)
 out[rows[0].rec.index as uint]=v

main() uses io:
 a Row[1]
 b uint[1]
 fill(a,b)
 print_u(b[0])
"""


# A saved local address can reach a builtin store on the next iteration.
BUILTIN_STORE = """\
mut _slots uint[2]
cell(i uint) *uint uses state:
 assert(i<2)
 &_slots[i]

main() uses io state:
 x uint=0
 STORE
 q=cell(1)
 *q=7
 assert(_slots[0]==(&x) as uint)
 print_u(_slots[1])
"""


# Evaluate the destination once, then the value. Preserve both neighboring bytes.
PACKED_STORE = """\
packed struct Row: left byte,value uint,right byte
mut _row Row
mut _word uint=0
mut _order uint=0
cell(i uint) *uint uses state mem:
 _order=_order*10+i
 if i==1: return &_word
 &_row.value

next() uint uses state:
 _order=_order*10+3
 7

main() uses io state mem:
 x uint=0
 _row=Row{11,0,22}
 trust:
  store(cell(1),(&x) as uint)
  store(cell(2),next())
 assert(_order==123&&_word==(&x) as uint)
 assert(_row.left==11&&_row.right==22)
 print_u(_row.value)
"""


# A loop backedge joins two cursor states before the checked frame access.
HISTOGRAM = """\
main() uses io:
 counts {ty}[{n}]
 for x in [0 as {key},1,{last},2,1,{last},3,{last},{last}][..]:
  counts[x] += 1
 print_u(counts[{last}] as uint)
"""


def computed_float_slots(image, size_code):
    start, size = parse_elf64_text(image)
    load, store = 0x07, 0x27
    accesses = {load: set(), store: set()}
    previous = 0
    frame = None
    for word, in struct.iter_unpack("<I", image[start:start + size]):
        opcode, rd = word & 0x7f, (word >> 7) & 31
        base, funct3 = (word >> 15) & 31, (word >> 12) & 7
        # LUI t6 followed by ADD t6, sp/s0, t6 forms the base of a wide spill.
        if word in (0x01f1_0fb3, 0x01f4_0fb3) and previous & 0xfff == 0xfb7:
            upper = previous & 0xffff_f000
            frame = (base, upper) if upper else None
        elif opcode in (0x63, 0x67, 0x6f, 0x73) or (rd == 31 and opcode not in (0x23, 0x27)):
            frame = None
        if frame is not None and base == 31 and funct3 == size_code and opcode in accesses:
            imm = word >> 20 if opcode == load else ((word >> 25) << 5) | rd
            offset = frame[1] + ((imm ^ 0x800) - 0x800)
            accesses[opcode].add((frame[0], offset))
        previous = word
    return accesses[load] & accesses[store]


def cases():
    yield SOURCE, "--release", b"931\n", None
    for mode in (None, "--release"):
        yield PACKED_STORE, mode, b"7\n", None
        for store in ("p=cell(0)\n trust: store(p,(&x) as uint)",
                      "v=0\n for _..2:\n  trust: store(cell(0),v)\n  v=(&x) as uint"):
            yield BUILTIN_STORE.replace("STORE", store), mode, b"7\n", None
        yield REASSIGN, mode, b"5\n8\n", None
        for ty, value in (("uint", "pair(v)"), ("uint", "missing() ?? pair(v)"), ("byte", "local")):
            yield FIELD.replace("SIZE", ty).replace("VALUE", value), mode, b"42\n", None
        yield CATCH, mode, b"2\n1\n", None
    for ty, key, n in (("byte", "byte", 5), ("uint", "u16", 65535)):
        yield HISTOGRAM.format(ty=ty, key=key, n=n, last=n - 1), "--release", b"4\n", None
    base = "((p as uint)+8)"
    for expr in (f"{base}|(tag&8)", f"(tag&8)|{base}", f"{base}|8"):
        for mode in ("--debug", "--release"):
            yield MASKED.format(expr=expr), mode, b"42\n42\n", None
    for ty, size_code, far_count in (("f32", 2, 1024), ("f64", 3, 512)):
        for count in (2, far_count):
            for mode in (None, "--release"):
                yield SPILLS.format(ty=ty, count=count), mode, b"4\n3\n1\n", (size_code, count == far_count)
    for mode in (None, "--release"):
        yield WIDE_TUPLE.format(pair=NARROW_FIELDS, bindings="_,ok,value", fields="ok,value"), mode, b"2\n", None
        for size in (8, 9):
            last = size - 1
            pair = ARRAY_FIELD.format(size=size, last=last)
            fields = f"b[{last}]==42,b[{last}] as word"
            yield WIDE_TUPLE.format(pair=pair, bindings="_,b", fields=fields), mode, b"2\n", None
        yield INDEXED_PAIR, mode, b"19\n", None
        small = COUNTDOWN.replace("CAPACITY", "8")
        yield small.replace("INITIALIZER", "Pair{i+1,i+2}"), mode, b"0\n12\n36\n656\n", None
        # The far frame spills both the limit at the comparison and the length at the loop.
        call = COUNTDOWN.replace("INITIALIZER", "other(src)")
        one = call.replace("CAPACITY", "1").replace("[0,1,os.argc()+1,8]", "[0,os.argc()]")
        yield one, mode, b"0\n16\n", None
        if mode == "--release":
            yield one, "--release --debug", b"0\n16\n", None
        for capacity in ("8", "160"):
            yield call.replace("CAPACITY", capacity), mode, b"0\n16\n32\n128\n", None
        yield SPLIT_WORD, mode, b"2\n", None
    for count, layout in ((8, ""), (15, ""), (63, "packed ")):
        source = WIDE_RECORD.format(count=count, layout=layout)
        for mode in (None, "--release"):
            yield source, mode, b"2\n", None
    for ty, read, body in (
        ("", "*item.p==5", "item=Record{p=&b}\n value=read(item)"),
        ("", "*item.p==5", "value=read(Record{p=&b})"),
        ("?", "if p=item.p: *p==5 else: false", "value=read(Record{p=&b})"),
    ):
        for mode in (None, "--release"):
            yield PACKED.format(ty=ty, read=read, body=body), mode, b"1\n", None
    for mode in (None, "--debug", "--release"):
        yield PAIR, mode, b"11\n1\n2121\n", None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        if args.require_emu:
            parser.error("RV64 execution is required")
        print(f"SKIP {TARGET} runner is unavailable")
        return 0

    compiler = args.qq.resolve()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    counts = {"dev": 0, "release": 0}
    computed = 0
    with tempfile.TemporaryDirectory(prefix="qq_rv64_callee_restore_") as tmp:
        work = Path(tmp).resolve()
        probe = build_probe(compiler, ROOT, work, settings, direct=direct_runner("x86_64-linux", ROOT) == ())
        source, binary, plain = work / "restore.qq", work / "restore", work / "plain"
        for index, (program, mode, expected, spill_layout) in enumerate(cases(), 1):
            source.write_text(program, encoding="utf-8")
            flags = (mode or "").split()
            release = "--release" in flags
            profile = "release" if release else "dev"
            if "--debug" in flags:
                profile += " debug"
            label = f"{TARGET} case {index} {profile}"
            opts = dict(release=release, debug="--debug" in flags, cwd=ROOT)
            ordinary = build_receipt(compiler, None, TARGET, source, plain, settings, **opts)
            verified = build_receipt(compiler, probe, TARGET, source, binary, settings, **opts)
            if ordinary["release"] is not release or verified["release"] is not release:
                raise ValueError(f"{label} has the wrong receipt profile")
            if ordinary["source_sha256"] != verified["source_sha256"]:
                raise ValueError(f"{label} has different receipt source digests")
            image = binary.read_bytes()
            if image != plain.read_bytes():
                raise ValueError(f"{label}: --verify-output changed the RV64 artifact")
            if spill_layout is not None:
                size_code, far = spill_layout
                if bool(computed_float_slots(image, size_code)) != far:
                    want = "expected" if far else "unexpected"
                    raise ValueError(f"{label}: {want} computed f{8 << size_code} stack spills")
                computed += int(far)
            result = subprocess.run([*runner, binary], capture_output=True, timeout=15)
            actual = result.returncode, result.stdout, result.stderr
            want = 0, expected, b""
            if actual != want:
                raise ValueError(f"{label} expected {want!r}, got {actual!r}")
            counts["release" if release else "dev"] += 1
    print(f"PASS RV64 frame restore with {counts['dev']} dev and {counts['release']} release verifier replays"
          f" and {computed} computed float spill cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
