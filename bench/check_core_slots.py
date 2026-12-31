#!/usr/bin/env python3
"""Check the generated C11 for live-slot permutations and storage lifetimes with CBMC and Z3."""
import argparse
import json
from pathlib import Path
import re
import shutil
import tempfile

from check_sync_gate_interleavings import check as check_gate_pair
from check_sync_gate_interleavings import install_copy_model
from seed_fixture import ROOT, seed_copy
from torture_output import run_cmd, std_path

# The array contents, length and indices are independent symbolic inputs.
# The unchanged tail matters when an operation receives a proper prefix.
SOURCE = """import _core_unsafe as slot
extern nondet_uint() uint uses mem
main() uses mem panic:
 n=nondet_uint()%8; a=nondet_uint()%8; b=nondet_uint()%8
 v byte[7]
 for i..7: v[i]=nondet_uint() as byte
 original=v
"""
CASES = {
    "swap": """ if a<n&&b<n:
  slot.swap_at(v[..n],a,b)
  for i..7: assert(v[i]==original[if i==a: b elif i==b: a else: i])
""",
    "reverse": """ slot.reverse(v[..n])
 for i..7: assert(v[i]==original[if i<n: n-1-i else: i])
""",
    "rotate": """ slot.rotate_right(v[..n])
 for i..7:
  src=if i>=n: i elif i==0: n-1 else: i-1
  assert(v[i]==original[src])
""",
}
# Copying within a sub-slice must use the original record values even when
# the destination overlaps the source. Include the records outside the slice.
PADDED_COPY = """import std/mem
extern nondet_uint() uint uses mem
struct Sample: tag byte,value word
main() uses mem panic:
 lo=nondet_uint()%4; hi=nondet_uint()%4
 if hi<lo: return
 dst=nondet_uint()%4; src=nondet_uint()%4; n=nondet_uint()%4
 width=hi-lo
 if dst>width||src>width||n>width-dst||n>width-src: return
 a Sample[3]; before Sample[3]
 for i..3:
  item=Sample{nondet_uint() as byte,nondet_uint() as word}
  a[i]=item; before[i]=item
 assert(Sample.size>byte.size+word.size)
 mem.copy_within(a[lo..hi],dst,src,n)
 i=nondet_uint()%3; d=lo+dst
 j=if i>=d&&i<d+n: lo+src+(i-d) else: i
 assert(a[i].tag==before[j].tag&&a[i].value==before[j].value)
"""
# Raw encodings range over every scalar bit pattern. A write through the
# key view must reach the same slot and preserve every other slot.
FLOAT_KEYS = """import _core_unsafe as slot
import _bit_repr: bitcast
extern nondet_uint() uint uses mem
main() uses mem panic:
 lo=nondet_uint()%5; hi=nondet_uint()%5
 if hi<lo: return
 i=nondet_uint()%4; j=nondet_uint()%4
 x=nondet_uint() as {key}; y=nondet_uint() as {key}
 a {fp}[4]
 a[i]=bitcast<{key},{fp}>(x)
 keys=slot.float_keys<{fp},{key}>(a[lo..hi])
 assert(keys.len==hi-lo)
 if lo<=i&&i<hi:
  assert(keys[i-lo]==x)
  keys[i-lo]=y
  assert(bitcast<{fp},{key}>(a[i])==y)
 if j!=i: assert(bitcast<{fp},{key}>(a[j])==0)
"""
# The prefix has moved out. Only the suffix still owns live objects.
# A base-eight trace distinguishes every order for at most seven owners.
RETIRE = """import _core_unsafe as slot
extern nondet_uint() uint uses mem
mut trace=0
struct Owner: id byte
Owner.close() uses state: trace=trace*8+(id as uint)
main() uses mem panic alloc state:
 n=nondet_uint()%8; start=nondet_uint()%8
 if start>n: return
 p=slot.storage<Owner>(n)
 assert(((p as uint)==0)==(n==0))
 expected=0
 for i in start..n:
  store(p+i*Owner.size,Owner{(i+1) as byte})
  expected=expected*8+i+1
 saved=p
 data=p as *byte
 slot.clear_pair(&p,&data)
 assert((p as uint)==0&&(data as uint)==0&&trace==0)
 slot.retire(&saved,start,n)
 assert((saved as uint)==0&&trace==expected)
 slot.dispose(&saved)
 assert((saved as uint)==0&&trace==expected)
"""
# Zero-sized owners have no backing storage and still need one close each.
ZERO_OWNER = """import _core_unsafe as slot
extern nondet_uint() uint uses mem
mut retired=0
struct Owner:
Owner.close() uses state: retired++

exchange() uses state panic:
 a=Owner{}
 b=Owner{}
 old=slot.replace(&a,Owner{})
 slot.swap(&a,&b)
 assert(retired==0)
 old.close()
 assert(retired==1)

main() uses mem panic alloc state:
 assert(Owner.size==0)
 exchange()
 assert(retired==3)
 n=nondet_uint()%8; start=nondet_uint()%8
 if start>n: return
 p=slot.storage<Owner>(n)
 assert((p as uint)==(if n==0: 0 else: Owner.align))
 slot.retire(&p,start,n)
 assert((p as uint)==0&&retired==3+n-start)
 slot.retire(&p,0,0)
 assert((p as uint)==0&&retired==3+n-start)
"""
# The prefix length and every payload word are independent symbolic inputs.
# Each eight-byte slot has padding between the tag and the payload.
# The two live slot pointers may compare equal at runtime.
OWNER_ROTATE = """import _core_unsafe as slot
extern nondet_uint() uint uses mem
mut closes=0
mut trace=0
struct Owner: id byte,payload u32
Owner.close() uses state panic:
 assert(id>0&&id<=4)
 closes++
 trace=trace*8+(id as uint)
main() uses mem panic alloc state:
 n=nondet_uint()%4
 p=slot.storage<Owner>(3)
 payload u32[3]
 for i..3:
  payload[i]=nondet_uint() as u32
  store(p+i*Owner.size,Owner{(i+1) as byte,payload[i]})
 x=nondet_uint() as u32
 old=slot.replace(p,Owner{4 x})
 assert(closes==0&&old.id==1&&old.payload==payload[0]&&p.id==4&&p.payload==x)
 same=(nondet_uint()&1)==0
 other=if same: p else: &old
 trust {slot.swap(p,other)}
 if same:
  assert(closes==0&&old.id==1&&old.payload==payload[0]&&p.id==4&&p.payload==x)
  slot.swap(p,&old)
 assert(closes==0&&old.id==4&&old.payload==x)
 slot.rotate_right(p[..n])
 assert(closes==0)
 expected=0
 for i..3:
  src=if i>=n: i elif i==0: n-1 else: i-1
  q=p+i*Owner.size
  assert(q.id as uint==src+1)
  assert(q.payload==payload[src])
  expected=expected*8+src+1
 slot.retire(&p,0,3)
 assert(closes==3&&trace==expected)
 old.close()
 assert(closes==4&&trace==expected*8+4)
"""
EXCHANGE_OWNER = """extern nondet_uint() uint uses mem
mut trace=0
struct Owner: tag byte,payload u32
Owner.close() uses state: trace=trace*8+(tag as uint)
"""
# The nested replace consumes one displaced owner as the replacement for the other.
DIRECT_EXCHANGE = "import std/mem\n" + EXCHANGE_OWNER + """
exchange(x,y,z u32) uses state panic:
 a=Owner{1,x}
 b=Owner{2,y}
 mem.swap(&a,&b)
 assert(trace==0&&a.tag==2&&a.payload==y&&b.tag==1&&b.payload==x)
 old=mem.replace(&a,mem.replace(&b,Owner{3,z}))
 assert(trace==0&&old.tag==2&&old.payload==y)
 assert(a.tag==1&&a.payload==x&&b.tag==3&&b.payload==z)
 old.close()
 assert(trace==2)

main() uses mem panic state:
 exchange(nondet_uint() as u32,nondet_uint() as u32,nondet_uint() as u32)
 assert(trace==(2*8+3)*8+1)
"""
# The selected cell holds the first owner after either a self-swap or a distinct swap.
CELL_EXCHANGE = "import std/cell\n" + EXCHANGE_OWNER + """
exchange(x,y,z u32,same bool) uses state panic:
 a=cell.new(Owner{1,x})
 b=cell.new(Owner{2,y})
 p const *cell.Cell<Owner>=&a
 q const *cell.Cell<Owner>=if same: p else: &b
 p.swap(q)
 old=q.replace(Owner{3,z})
 assert(trace==0&&old.tag==1&&old.payload==x)
 left=cell.into_inner(a)
 right=cell.into_inner(b)
 updated=if same: &left else: &right
 other=if same: &right else: &left
 assert(trace==0&&updated.tag==3&&updated.payload==z&&other.tag==2&&other.payload==y)

main() uses mem panic state:
 same=(nondet_uint()&1)==0
 exchange(nondet_uint() as u32,nondet_uint() as u32,nondet_uint() as u32,same)
 assert(trace==(if same: (2*8+3)*8+1 else: (3*8+2)*8+1))
"""
# Model every three-operation replace/take sequence and the final drain.
# Mutate each live payload through its borrow before checking the displaced owner and close order.
OPTION_EXCHANGE = "import std/opt\n" + EXCHANGE_OWNER + """
struct Expected: tag uint,payload u32,trace uint
step(slot *?Owner,expected *Expected,id uint,put bool,value u32) uses panic state:
 if live=opt.as_mut(slot):
  assert(expected.tag!=0&&(live.tag as uint)==expected.tag&&live.payload==expected.payload)
  live.payload=~live.payload
  expected.payload=~expected.payload
 else: assert(expected.tag==0)
 prior=if put: opt.replace(slot,Owner{id as byte,value}) else: opt.take(slot)
 assert(trace==expected.trace)
 if old=prior:
  assert(expected.tag!=0&&(old.tag as uint)==expected.tag&&old.payload==expected.payload)
  old.close()
 else: assert(expected.tag==0)
 if expected.tag!=0: expected.trace=expected.trace*8+expected.tag
 assert(trace==expected.trace)
 expected.tag=if put: id else: 0
 expected.payload=value
 if current=opt.as_ref(slot):
  assert(expected.tag!=0&&(current.tag as uint)==expected.tag&&current.payload==expected.payload)
 else: assert(expected.tag==0)

main() uses mem panic state:
 assert(Owner.size>byte.size+u32.size)
 tag=nondet_uint()&1
 value=nondet_uint() as u32
 slot ?Owner=none
 if tag!=0: slot=Owner{tag as byte,value}
 expected=Expected{tag,value,0}
 step(&slot,&expected,2,(nondet_uint()&1)!=0,nondet_uint() as u32)
 step(&slot,&expected,3,(nondet_uint()&1)!=0,nondet_uint() as u32)
 step(&slot,&expected,4,(nondet_uint()&1)!=0,nondet_uint() as u32)
 step(&slot,&expected,0,false,0)
 assert(slot==none)
"""
# A fixed allocation leaves bytes past smaller capacities observable.
# The independent index checks both copied and untouched bytes.
ARENA = """import std/mem
extern nondet_uint() uint uses mem
check_dup() uses mem panic alloc:
 cap=nondet_uint()%5; used=nondet_uint()%5; n=nondet_uint()%8
 if used>cap: return
 a=mem.arena_new(4)
 a.cap=cap
 p=a.base
 assert(a.push(used,1)==p)
 src byte[7]
 for j..7: src[j]=nondet_uint() as byte
 original=src
 i=nondet_uint()%7; mark=nondet_uint() as byte
 if i<4: p[i]=mark
 if s=a.dup(src[..n] as str):
  assert(n<=cap-used&&s.len==n&&a.used==used+n)
  if n>0: assert(s.ptr as uint==p as uint+used)
 else: assert(n>cap-used&&a.used==used)
 assert(src[i]==original[i]&&a.base==p&&a.cap==cap)
 if i<4: assert(p[i]==if used<=i&&i<a.used: original[i-used] else: mark)
 a.reset()
 assert(a.used==0&&a.cap==cap&&a.base==p)
 a.close()
main() uses mem panic alloc:
 check_dup()
 cap=nondet_uint()%32; used=nondet_uint()%32
 if used>cap: return
 a=mem.arena_new(cap)
 base=a.base as uint
 assert((base==0)==(cap==0))
 assert(a.push(used,1) as uint==base)
 size=nondet_uint()
 alignment=nondet_uint()
 cur=base+used
 valid=alignment!=0&&(alignment&(alignment-1))==0
 aligned=(cur+alignment-1)&(0-alignment)
 got=a.push(size,alignment) as uint
 if valid&&cap>0&&aligned>=cur&&aligned-base<=cap&&size<=cap-(aligned-base):
  assert(got==aligned&&a.used==aligned-base+size)
 else: assert(got==0&&a.used==used)
 assert(a.base as uint==base&&a.cap==cap)
 a.close()
"""
# One live prefix byte makes the write unaligned. Check the actual writer
# with exactly enough room and with a previously allocated buffer one byte short.
# A symbolic index checks every byte without a verification loop.
FIXED_APPEND = """import std/bytes
extern nondet_uint() uint uses mem
main() uses mem panic alloc:
 cap={cap}
 prefix=nondet_uint() as byte
 value=nondet_uint()
 use w=bytes.writer_with_cap(cap)
 w.u8(prefix)
 original=w.buf.ptr as uint
 w.u{bits}_le(value)
 assert(w.len()=={width}+1&&w.buf.cap>=w.len())
 {capacity_check}
 contents=w.as_str()
 assert(contents[0]==prefix)
 i=nondet_uint()&({width}-1)
 assert(contents[1+i]==(value>>(8*i)) as byte)
"""
# Seed every allocated byte before setting the live length. An independent
# index covers the live prefix, the new zero bytes and the untouched spare tail.
ZERO_APPEND = """import std/bytes
extern nondet_uint() uint uses mem

sentinel(i,marks uint) byte: ((marks>>(8*i)) as byte)|1

main() uses mem panic alloc:
 cap=if (nondet_uint()&1)==0: 0 else: 4
 used=nondet_uint()&7
 if used>cap: return
 n=nondet_uint()&7; marks=nondet_uint()
 use w=bytes.writer_with_cap(cap)
 for i..cap: w.buf.ptr[i]=sentinel(i,marks)
 w.buf.len=used
 original=w.buf.ptr as uint
 w.zeros(n)
 end=used+n
 assert(w.len()==end&&w.buf.cap>=end)
 if end<=cap: assert(w.buf.cap==cap&&(w.buf.ptr as uint)==original)
 i=nondet_uint()&15
 if i<end:
  assert(w.as_str()[i]==(if i<used: sentinel(i,marks) else: 0))
 elif i<cap: assert(w.buf.ptr[i]==sentinel(i,marks))
"""
# Every word and the observed byte index are independent symbolic inputs.
# Check untouched bytes as well as the word and byte stores inside the window.
ZERO_WINDOWS = """import _core_unsafe as raw
extern nondet_uint() uint uses mem
main() uses mem panic:
 values uint[4]
 for j..values.len: values[j]=nondet_uint()
 i=nondet_uint()&31
 original=(values.ptr as *byte)[i]
{window}
{clear}
 assert((values.ptr as *byte)[i]==(if i>=start&&i-start<n: 0 else: original))
"""
ZERO_CASES = {
    "zero_prefix": (" start=0;n=nondet_uint()&63\n if n>values.len*uint.size: return",
                    " raw.zero_words_prefix(values.ptr,n)"),
    "zero_bytes": (" start=nondet_uint()&31;n=nondet_uint()&63\n if n>values.len*uint.size-start: return",
                   " raw.volatile_zero((values.ptr as *byte)+start,n)"),
    "zero_words": (" first=nondet_uint()&3;words=nondet_uint()&7\n if words>values.len-first: return\n"
                   " start=first*uint.size;n=words*uint.size",
                   " raw.volatile_zero(&values[first],words)"),
}
# The interleaving scan uses a small count. Check the full admission limit
# and preserve every live bit under sealing in the uncontended case.
GATE_WORD = """import _core_unsafe as raw
extern nondet_uint() uint uses mem
main() uses mem sync panic:
 start=nondet_uint()
 closed uint=1<<63
 g=raw.word_new(start)
 allow=start<closed-1
 assert(raw.enter(&g)==allow)
 live=start+(allow as uint)
 assert(raw.word_load(&g)==live)
 raw.seal(&g)
 want=if live<closed: live+closed else: live
 assert(raw.word_load(&g)==want)
 raw.seal(&g)
 assert(!raw.enter(&g)&&raw.word_load(&g)==want)
"""
# The host builtins are opaque to some CBMC releases. Snapshot before
# storing to model rotation. Stage 0 also moves 24-byte arena descriptors.
COPY = """static void *slot_move(void *dst, const void *src, size_t n) {
 unsigned char b[24];
 __CPROVER_assert(n<=sizeof b, "bounded host copy");
 for (size_t i=0;i<n;i++) b[i]=((const unsigned char *)src)[i];
 for (size_t i=0;i<n;i++) ((unsigned char *)dst)[i]=b[i];
 return dst;
}
static void *slot_copy(void *dst, const void *src, size_t n) {
 uintptr_t a=(uintptr_t)dst, b=(uintptr_t)src;
 __CPROVER_assert((a<b ? b-a : a-b)>=n, "disjoint memcpy");
 return slot_move(dst,src,n);
}
#define memcpy slot_copy
#define memmove slot_move"""
TRAP = """static _Noreturn void qq_trap(uint32_t c) {
 __CPROVER_assert(0, "unexpected trap");
 __CPROVER_assume(0);
}"""


# In one thread, load and compare-exchange see the actual current word.
# The emitted gate code still decides whether to admit, retry or seal.
ATOMIC_WORD = """static uint64_t word_load(uint64_t address) {
 return *(const uint64_t *)(uintptr_t)address;
}
static uint64_t word_compare(uint64_t address, uint64_t expected, uint64_t desired) {
 uint64_t *p=(uint64_t *)(uintptr_t)address;
 uint64_t old=*p;
 if (old==expected) *p=desired;
 return old;
}
#define qq_at_ld(p) word_load(p)
#define qq_cas(p,e,d) word_compare(p,e,d)
"""


def model(text, gate=False):
    text = install_copy_model(text, COPY)
    text, traps = re.subn(r"^QQ_COLD static _Noreturn void qq_trap\(uint32_t c\) ?\{.*\}$",
                          TRAP, text, flags=re.M)
    if traps != 1 or "qq_trap(1)" not in text or text.count('QQ_SYM("nondet_uint")') != 1:
        raise ValueError("unrecognized C11 runtime or missing assertion")
    if gate:
        text, atomic = re.subn(r'^extern .*QQ_SYM\("nondet_uint"\);$',
                               lambda m: ATOMIC_WORD + m[0], text, flags=re.M)
        if atomic != 1 or any(text.count(op + "(") < 3 for op in ("qq_at_ld", "qq_cas")):
            raise ValueError("unrecognized C11 gate operations")
    return re.sub(r"signal\(SIGPIPE, ?SIG_IGN\);", "", text)


def check(folder, qq, flags, name, source):
    def run(*cmd):
        rc, out, err, expired = run_cmd(list(map(str, cmd)), 90, folder)
        if rc or expired or err:
            raise ValueError(f"{name} exit={rc} timeout={expired}\n{out[-2000:]}{err}")
        return out

    (folder / "main.qq").write_text(source, encoding="utf-8")
    run(qq, "build", "-t", "c11", "--release", *flags, "-o", "driver.c", "main.qq")
    gate = name == "gate_word"
    c = model((folder / "driver.c").read_text(encoding="utf-8"), gate=gate)
    (folder / "model.c").write_text(c, encoding="utf-8")
    # Arena and writer setup can copy 24-byte descriptors.
    # Require the unwinding assertion for every loop.
    zero_window = name in ZERO_CASES
    unwind = ("--unwind", "9" if zero_window else "26" if name == "arena" else "18")
    append = name.startswith("append_")
    exchange = name in ("direct_exchange", "cell_exchange", "option_exchange")
    if append or gate or exchange:
        steps = "3" if gate else "5" if exchange else "10"
        unwind = ("--unwind", steps, "--unwindset", "slot_move.0:26,slot_move.1:26")
    # SAT avoids long array reasoning for symbolic permutations and heap copies.
    sat = append or exchange or name in (
        "reverse", "rotate", "owner_rotate", "padded_copy", "keys_f32", "keys_f64", "arena",
    )
    # Slicing keeps the volatile pointer checks small.
    solver = ("--slice-formula",) if gate or zero_window else () if sat else ("--z3",)
    data = json.loads(run("cbmc", "model.c", *unwind, "--unwinding-assertions",
                          "--memory-leak-check", "--bounds-check", "--pointer-check", "--pointer-overflow-check",
                          "--div-by-zero-check", "--signed-overflow-check", *solver, "--json-ui"))
    results = [p for row in data for p in row.get("result", [])]
    if ([row["cProverStatus"] for row in data if "cProverStatus" in row] != ["success"]
            or not any(p["description"] == "unexpected trap" for p in results)
            or any(p["status"] != "SUCCESS" for p in results)
            or any("no body for function" in row.get("messageText", "") and
                   "nondet_uint" not in row["messageText"] for row in data)):
        raise ValueError(f"incomplete bounded proof of {name}")
    print(f"PASS {qq.name} {name} with {len(results)} checked properties")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_slot_proof_") as work:
        folder = Path(work)
        shutil.copyfile(Path(std_path()) / "_core_unsafe.qq", folder / "_core_unsafe.qq")
        shutil.copyfile(Path(std_path()) / "_bit_repr.qq", folder / "_bit_repr.qq")
        # The model replaces the single reason-only reporter with a CBMC assertion.
        seed = seed_copy(folder, args.qqc.resolve())
        for compiler, flags in ((seed, ()), (args.qq.resolve(), ("--strip-traps",))):
            check_gate_pair(folder, compiler, flags, COPY)
            check(folder, compiler, flags, "padded_copy", PADDED_COPY)
            for name, body in CASES.items():
                check(folder, compiler, flags, name, SOURCE + body)
            for fp, key in (("f32", "i32"), ("f64", "int")):
                check(folder, compiler, flags, f"keys_{fp}", FLOAT_KEYS.format(fp=fp, key=key))
            check(folder, compiler, flags, "retire", RETIRE)
            check(folder, compiler, flags, "zero_owner", ZERO_OWNER)
            check(folder, compiler, flags, "owner_rotate", OWNER_ROTATE)
            check(folder, compiler, flags, "direct_exchange", DIRECT_EXCHANGE)
            check(folder, compiler, flags, "cell_exchange", CELL_EXCHANGE)
            check(folder, compiler, flags, "option_exchange", OPTION_EXCHANGE)
            check(folder, compiler, flags, "arena", ARENA)
            check(folder, compiler, flags, "gate_word", GATE_WORD)
            for name, (window, clear) in ZERO_CASES.items():
                check(folder, compiler, flags, name, ZERO_WINDOWS.format(window=window, clear=clear))
            check(folder, compiler, flags, "append_zeroes", ZERO_APPEND)
            for width in (2, 4, 8):
                bits = width * 8
                for cap, capacity_check in (
                    (width, "assert(w.buf.cap>cap)"),
                    (width + 1, "assert(w.buf.cap==cap&&(w.buf.ptr as uint)==original)"),
                ):
                    source = FIXED_APPEND.format(width=width, bits=bits, cap=cap, capacity_check=capacity_check)
                    check(folder, compiler, flags, f"append_u{bits}_cap{cap}", source)


if __name__ == "__main__":
    main()
