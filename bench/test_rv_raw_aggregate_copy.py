#!/usr/bin/env python3
"""Check aggregate copy lowering on raw and Linux RISC-V targets."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import verified_artifact
from emu_smoke import HAS_UNICORN, run_elf_rv64, run_raw_rv32_kernel, run_raw_rv64_kernel

ROOT = Path(__file__).resolve().parents[1]
SIZES = (1, 2, 3, 4, 7, 8, 15, 16, 23, 24, 25, 31, 32)


# The odd stride visits every alignment, including a descriptor at offset zero.
DESCRIPTORS = """
packed struct Entry: name str, left byte, body []byte, right byte[2]

read(p const *Entry,i uint) bool:
 s=p.body[1..]
 p.name.len==5&&p.name=="hello"&&p.name[i]==108&&p.body.len==3&&s[0]==8&&(p.body?[i]??0)==9

advance(field *[]byte) uses mem:
 *field=(*field)[1..]

descriptors() uses mem:
 data=[7 as byte,8,9]
 rows Entry[8]
 for i..8:
  rows[i]=Entry{name="hello" left=37 body=data[..] right=[41,43]}
  assert(read(&rows[i],2)&&rows[i].body.ptr==data.ptr)
  advance(&rows[i].body)
  assert(rows[i].body.len==2&&rows[i].body[0]==8&&rows[i].body[1]==9)
  assert(rows[i].left==37&&rows[i].right[0]==41&&rows[i].right[1]==43)
"""
CHECKED_INDEX = DESCRIPTORS + """
struct Triple: a,b,c byte
packed struct Row: head byte, nums [2]uint, tail byte
packed struct Result: head byte, num ?uint, tail byte

pick(p const *Row,items const []Triple,i uint) bool:
 r=Result{23,p.nums?[i],29}
 if r.head!=23 || r.tail!=29: return false
 t=items?[i]
 if i>=2: return r.num==none && t==none
 v=t ?? Triple{0,0,0}
 (r.num ?? 0)==42 && v.a==4 && v.b==5 && v.c==6

main() int uses mem:
 descriptors()
 row=Row{17,[13,42],19}
 a=[Triple{1,2,3},Triple{4,5,6}]
 if !(pick(&row,a[..],1) && pick(&row,a[..],2) && pick(&row,a[..],4294967297)): return 1
 if row.head!=17 || row.tail!=19: return 2
 7
"""


def program():
    cases = ["payload(row, i uint) byte: (row * 53 + i * 29 + 17) as byte\n"]
    for n in SIZES:
        # An odd stride covers every residue modulo eight in eight rows.
        suffix = 1 if n % 2 else 2
        cases.append(f"""
struct Row{n}:
 before byte
 value byte[{n}]
 after byte[{suffix}]

copy{n}(s const *Row{n}, d *Row{n}) uses mem:
 (*d).value = (*s).value

check{n}() uses mem:
 sources Row{n}[8]
 results Row{n}[8]
 for s..8:
  for j..{n}: sources[s].value[j] = payload(s, j)
 for d..8:
  results[d].before = 41
  for j..{suffix}: results[d].after[j] = (113 + j) as byte
 for s..8:
  for d..8:
   copy{n}(&sources[s], &results[d])
   assert(results[d].before == 41)
   for j..{suffix}: assert(results[d].after[j] == (113 + j) as byte)
   for j..{n}: assert(results[d].value[j] == payload(s, j))
""")
    # BI_STORE receives the aggregate load as a runtime pointer. The source and
    # destination deliberately overlap by two bytes and have byte alignment.
    cases.append("""
struct AliasRow:
 value byte[3]

frame_interior_pointer() uint uses mem:
 values byte[4] = [10, 20, 30, 40]
 p = &values[0]
 p += 2
 first = *p as uint
 p -= 1
 first * 100 + (*p as uint)

check_overlap() uses mem:
 assert(frame_interior_pointer() == 3020)
 buf byte[8]
 for i..8: buf[i] = (i + 1) as byte
 trust:
  src = buf.ptr as const *AliasRow
  dst = (buf.ptr + 1) as *AliasRow
  store(dst, load(src))
 assert(buf[0] == 1 && buf[1] == 1 && buf[2] == 2 && buf[3] == 3)
 assert(buf[4] == 5 && buf[5] == 6 && buf[6] == 7 && buf[7] == 8)
""")
    # The aggregate copy must preserve live arguments in both A1 and A2.
    cases.append("""
keep_live(src const *AliasRow, a, b word, dst *AliasRow, c word) word uses mem:
 store(dst, load(src))
 a * 17 + b * 19 + c * 23

check_live() uses mem:
 src = AliasRow{value=[3, 7, 11]}
 dst AliasRow
 assert(keep_live(&src, 13, 17, &dst, 19) == 981)
 assert(dst.value[0] == 3 && dst.value[1] == 7 && dst.value[2] == 11)
""")
    # Unknown packed addresses must avoid paired stores. Aligned local fields may use them.
    cases.append("""
struct Pair:
 lo, hi uint

struct Holder:
 pad byte
 pair Pair

packed struct Box:
 before byte
 pair Pair
 after byte

assign(box *Box) uses mem:
 value = Pair{lo=193 hi=227}
 (*box).pair = value

check_pair() uses mem:
 holder Holder
 value = Pair{lo=193 hi=227}
 holder.pad = 41
 holder.pair = value
 assert(holder.pad == 41 && holder.pair.lo == 193 && holder.pair.hi == 227)
 pairs Box[8]
 for i..8:
  pairs[i].before = 41
  pairs[i].after = 113
  assign(&pairs[i])
  copy = pairs[i].pair
  assert(pairs[i].before == 41 && pairs[i].after == 113)
  assert(copy.lo == 193 && copy.hi == 227)
""")
    # Propagating none writes a packed optional through the caller's hidden sret slot.
    cases.append("""
struct Payload:
 data byte[8]

packed struct OptionalRow:
 before byte
 item ?Payload
 after byte

propagate(input ?Payload) ?Payload:
 value = input?
 value

check_packed_optional() uses mem:
 row = OptionalRow{before=19 item=propagate(none) after=49}
 assert(row.before == 19 && row.after == 49 && row.item == none)
""")
    # Fourteen raw RV32 inline copies put the enclosing branch beyond B-type range.
    cases.append("""
struct RangeRow:
 head uint
 value byte[24]

copy_range(s const *RangeRow, d *RangeRow, take bool) uses mem:
 if take:
""" + "".join("  (*d).value = (*s).value\n" for _ in range(14)))
    cases.append("""
check_range() uses mem:
 s RangeRow
 d RangeRow
 s.value[23] = 99
 copy_range(&s, &d, false)
 assert(d.value[23] == 0)
 copy_range(&s, &d, true)
 assert(d.value[23] == 99)

struct ZeroChild:
 payload byte[8]

struct ZeroRow:
 pad byte
 child ZeroChild

check_nested_zero():
 x = ZeroRow{pad=17 child=ZeroChild{}}
 assert(x.pad == 17 && x.child.payload[7] == 0)

struct LargeZero:
 payload byte[256]

check_large_zero():
 x = LargeZero{}
 for i..256: assert(x.payload[i] == 0)
""")
    main = (
        "\nmain() int uses mem:\n"
        + "".join(f" check{n}()\n" for n in SIZES)
        + " check_overlap()\n check_live()\n check_pair()\n check_packed_optional()\n check_range()\n"
        + " descriptors()\n check_nested_zero()\n check_large_zero()\n return 7\n"
    )
    return DESCRIPTORS + "\n".join(cases) + main


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not HAS_UNICORN:
        parser.error("Unicorn with RISC-V support is required")
    with tempfile.TemporaryDirectory(prefix="qq_rv_raw_aggregate_copy_") as temporary:
        directory = Path(temporary)
        source = directory / "copy.qq"
        source.write_text(program(), encoding="utf-8")
        env = dict(os.environ, QQ_STD=str(ROOT / "std"))
        for bits in (32, 64):
            for flags in ([], ["--release"]):
                profile = "release" if flags else "dev"
                image = directory / f"rv{bits}-{profile}.raw"
                receipt = image.with_suffix(".json")
                verify = ["--verify-output", "--receipt", str(receipt)] if bits == 32 else []
                subprocess.run([args.qq.resolve(), "build", *flags, "-t", f"riscv{bits}-raw", "--freestanding",
                                "--stack-limit", "4096", *verify, "-o", image, source], check=True, timeout=45, env=env)
                align = dict(aligned_reads=True, aligned_writes=True)
                if bits == 64:
                    result = run_raw_rv64_kernel(image, require_return=True, **align)
                    expected = b""
                else:
                    verified_artifact(receipt.read_bytes(), image, "riscv32-raw", bool(flags))
                    result = run_raw_rv32_kernel(image, **align)
                    expected = (b"", 7)
                if result != expected:
                    raise AssertionError(f"{image.name}: unexpected execution result {result!r}")
                print(
                    f"RV{bits} {profile} passed {len(SIZES) * 64} aligned-access copy checks, "
                    "misaligned packed fields, optional-sret clears, overlap, local aggregates and zeroing"
                )
        checked_source = directory / "checked-index.qq"
        checked_source.write_text(CHECKED_INDEX, encoding="utf-8")
        for case, qq_source, align in (
            ("copy", source, {}),
            ("checked-index", checked_source, dict(aligned_reads=True, aligned_writes=True)),
        ):
            for flags in ([], ["--release"]):
                profile = "release" if flags else "dev"
                image = directory / f"rv64-linux-{profile}-{case}"
                receipt = image.with_suffix(".json")
                subprocess.run([args.qq.resolve(), "build", *flags, "-t", "riscv64-linux",
                                "--verify-output", "--receipt", str(receipt), "-o", image, qq_source],
                               check=True, timeout=45, env=env)
                verified_artifact(receipt.read_bytes(), image, "riscv64-linux", bool(flags))
                result = run_elf_rv64(image, **align)
                if result != (7, b"", b""):
                    raise AssertionError(f"{image.name}: unexpected execution result {result!r}")
                print(f"RV64 Linux {profile} passed {case}")



if __name__ == "__main__":
    main()
