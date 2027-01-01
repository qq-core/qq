#!/usr/bin/env python3
"""Check scalar accesses through packed RISC-V fields."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from emu_smoke import HAS_UNICORN, run_elf_rv64, run_raw_rv32_kernel, run_raw_rv64_kernel

ROOT = Path(__file__).resolve().parents[1]
OPTIONAL_AGGREGATES = """
struct Pair: lo uint, hi uint
packed struct Row: head byte, value ?Pair, tail byte

pick(p const *Row) ?uint:
 pair = p.value?
 assert(pair.hi==~pair.lo && pair.lo==p.value?.lo)
 pair.lo

supply(count *uint, x uint) Pair uses mem:
 *count+=1
 Pair{x,~x}

set(p *Row,count *uint,x uint) uses mem:
 p.value ??= supply(count,x)

main() int uses mem:
 x uint = 0x8afdba80666ee77a
 row = Row{17,none,19}
 count uint = 0
 assert(pick(&row)==none)
 set(&row,&count,x)
 set(&row,&count,31)
 pair = row.value ?? supply(&count,41)
 assert(count==1 && pair.lo==x && pair.hi==~x)
 assert((pick(&row) ?? 0)==x)
 if v = row.value: assert(v.lo==x && v.hi==~x)
 else: assert(false)
 assert(row.head==17 && row.tail==19)
 local=Row{23,none,29}
 local.value ??= supply(&count,31)
 local.value ??= supply(&count,37)
 assert(count==2 && (pick(&local) ?? 0)==31)
 assert(local.head==23 && local.tail==29)
 7
"""

SOURCE = """
struct AlignedRow:
 before byte
 value ?uint
 after byte

packed struct ScalarRow:
 before byte
 value ?uint
 after byte

packed struct NarrowRow:
 before byte
 h ?i16
 w ?i32
 after byte

packed struct PointerRow:
 before byte
 value ?*byte
 after byte

scalar_result() ?uint:
 return 79

check_narrow():
 n = NarrowRow{before=61 h=-4938 w=-1864730234 after=71}
 assert((n.h ?? 0) == -4938 && (n.w ?? 0) == -1864730234)
 seen = false
 while value = n.h:
  assert(value == -4938)
  seen = true
  break
 assert(seen)
 assert(n.before == 61 && n.after == 71)

read_scalar(row *ScalarRow) ?uint uses mem:
 value = (*row).value?
 value

read_aligned(row *AlignedRow) ?uint uses mem:
 value = (*row).value?
 value

read_pointer(row *PointerRow) ?*byte uses mem:
 value = (*row).value?
 value

main() int uses mem:
 expected uint = 0xd7b3590123f48162
 direct = ScalarRow{before=13 value=expected after=59}
 assert((direct.value ?? 0) == expected && direct.before == 13 && direct.after == 59)
 returned = ScalarRow{before=17 value=scalar_result() after=31}
 assert((returned.value ?? 0) == 79 && returned.before == 17 && returned.after == 31)
 check_narrow()
 scalar = ScalarRow{before=19 value=none after=49}
 scalar.value ??= expected
 scalar.value ??= 1
 assert(scalar.before == 19 && scalar.after == 49)
 if value = scalar.value: assert(value == expected)
 else: assert(false)
 assert((read_scalar(&scalar) ?? 0) == expected)
 seen = false
 while value = scalar.value:
  assert(value == expected)
  seen = true
  break
 assert(seen)
 scalar.value = none
 assert(read_scalar(&scalar) == none)
 assert(scalar.before == 19 && scalar.after == 49)

 data byte = 73
 pointer = PointerRow{before=23 value=&data after=59}
 if value = pointer.value: assert(*value == 73)
 else: assert(false)
 pointer.value = none
 pointer.value ??= &data
 assert(pointer.before == 23 && pointer.after == 59)
 if value = pointer.value: assert(*value == 73)
 else: assert(false)
 if value = read_pointer(&pointer): assert(*value == 73)
 else: assert(false)

 aligned = AlignedRow{before=29 value=none after=67}
 aligned.value ??= expected
 assert(aligned.before == 29 && aligned.after == 67)
 if value = aligned.value: assert(value == expected)
 else: assert(false)
 assert((read_aligned(&aligned) ?? 0) == expected)
 return 7
"""

ORDINARY_FIELDS = """
enum Kind: low,high

packed struct Frame:
 before byte
 small i16
 state i32
 wide uint
 kind Kind
 ptr *byte
 after byte

packed struct Row: state i32, flag byte

read(p const *Row) int: p.state as int

packed struct Inner: x i32, y int
packed struct Record: tag byte, inner Inner

check_join(out *byte):
 r=Record{19,Inner{-77,-99999999999}}
 assert(r.inner.x as int == -77 && r.inner.y == -99999999999)
 *out=r.tag

struct Entry: values int[2]
packed struct Table: tag byte, entries Entry[2]

through(p const *Frame) uint:
 assert((*p).state as int == -2000004097)
 p.wide

element(p const *Table,i,j uint) int: p.entries[i].values[j]

main() int uses mem:
 value byte = 93
 w uint = 0x80a0d15ebc42901f
 near = Frame{17,-18573,-2000004097,w,.high,&value,71}
 pad byte[2100]
 pad[2099] = 3
 far = Frame{41,12345,2000004097,~w,.low,&value,23}
 assert(near.before==17 && near.after==71 && far.before==41 && far.after==23)
 assert(near.small as int == -18573 && near.state as int == -2000004097)
 assert(far.small as int == 12345 && far.state as int == 2000004097)
 assert(near.wide==w && far.wide==~w && near.kind==.high && far.kind==.low)
 assert(*near.ptr==93 && *far.ptr==93 && pad[2099]==3)
 rows = [Row{192,63},Row{-2000004097,41}]
 assert(read(&rows[0])==192 && read(&rows[1]) == -2000004097)
 assert(through(&near)==w)
 check_join(&value)
 assert(value==19)
 table = Table{1,[Entry{[-123456789987654321,2]},Entry{[3,-2000004097]}]}
 assert(element(&table,0,0) == -123456789987654321 && element(&table,1,1) == -2000004097)
 return 7
"""

FLOAT_FIELDS = """
packed struct Sample: tag byte, x f32, values f64[2]

Sample.total(i uint) f64: x as f64 + values[i]
measure(p const *Sample) f64: p.values[0] * 2.0 - (p.x as f64)

main() int:
 s = Sample{1,-7.25,[91.5,-9.5]}
 assert(measure(&s)==190.25 && s.total(1) == -16.75)
 7
"""

CALL_SOURCE = """
packed struct PackedReturn:
 before byte
 value ?uint
 after byte

struct NaturalReturn:
 before byte
 value ?uint
 after byte

struct Source:
 bias uint

iface Read:
 get(flag bool) ?uint

Source.get(flag bool) ?uint:
 if flag: return self.bias
 return none

read(flag bool) ?uint:
 if flag: return 0xfedc0123ab987654
 return none

via_indirect(f fn(bool) ?uint, flag bool) PackedReturn:
 PackedReturn{before=17 value=f(flag) after=41}

via_iface(s Read, flag bool) PackedReturn:
 PackedReturn{before=19 value=s.get(flag) after=43}

main() int:
 expected uint = 0xfedc0123ab987654
 direct = PackedReturn{before=13 value=read(true) after=31}
 assert(direct.before == 13 && direct.after == 31 && (direct.value ?? 0) == expected)
 empty = PackedReturn{before=11 value=read(false) after=29}
 assert(empty.before == 11 && empty.after == 29 && empty.value == none)
 f fn(bool) ?uint = read
 indirect = via_indirect(f, true)
 assert(indirect.before == 17 && indirect.after == 41 && (indirect.value ?? 0) == expected)
 indirect_none = via_indirect(f, false)
 assert(indirect_none.before == 17 && indirect_none.after == 41 && indirect_none.value == none)
 source = Source{bias=expected}
 iface_value = via_iface(&source, true)
 assert(iface_value.before == 19 && iface_value.after == 43 && (iface_value.value ?? 0) == expected)
 iface_none = via_iface(&source, false)
 assert(iface_none.before == 19 && iface_none.after == 43 && iface_none.value == none)
 aligned = NaturalReturn{before=23 value=read(true) after=59}
 assert(aligned.before == 23 && aligned.after == 59 && (aligned.value ?? 0) == expected)
 return 7
"""

FIELD_STORES = """
struct Inner: lane i32[2]
packed struct Cell: wide uint, narrow i16, inner Inner, link const *byte, tail byte

Cell.update(x i16,w uint):
 narrow=x
 narrow max= -21004
 narrow--
 wide=w
 wide++
 wide+=9
 wide min= 0xabcdefff0000000a

write(p *Cell,i uint,v i32):
 with p
 inner.lane[i]=v
 inner.lane[i]+=7
 inner.lane[i] min= -2000003900

main() int uses mem:
 a byte=67
 b byte=93
 cell=Cell{0,12,Inner{[13,14]},&a,15}
 rows=[cell,cell]
 rows[1].link=&b
 rows[1].update(-22000,0xabcdeffeffffffff)
 write(&rows[1],1,-2000004000)
 assert(rows[1].tail==15 && *rows[1].link==93)
 assert(rows[1].wide==0xabcdefff00000009 && rows[1].narrow == -21005)
 assert(rows[1].inner.lane[0]==13 && rows[1].inner.lane[1] == -2000003993)
 assert(rows[0].wide==0 && *rows[0].link==67 && rows[0].tail==15)
 return 7
"""

AGGREGATES = """
struct Pair: lo uint, hi uint
packed struct Row: head byte, pair Pair, spare ?uint, tail byte

make(x uint) Pair: Pair{x,~x}
read(p const *Row) Pair: p.pair

update(p *Row,x uint) bool:
 value=Pair{x,~x}
 p.pair=value
 copy=p.pair
 copy.lo==x && copy.hi==~x

main() int:
 row=Row{17,make(3),none,19}
 pair=read(&row)
 assert(pair.lo==3 && pair.hi==~(3 as uint))
 assert(update(&row,0x8afdba80666ee77a))
 assert(row.head==17 && row.tail==19 && row.spare==none)
 7
"""


DISPATCH = """
iface Read:
 add(x uint) uint
 get() ?uint

struct First: n uint
struct Second: n uint
First.add(x uint) uint: self.n+x
First.get() ?uint: self.n
Second.add(x uint) uint: self.n+x+1
Second.get() ?uint: none

fetch(s Read) uint:
 x=s.get() ?? 1
 s.add(x)

main() int:
 a=First{2}
 b=Second{3}
 assert(fetch(&a)==4 && fetch(&b)==5)
 7
"""


def run_matrix(qq, work, source, fixture, label, extra_flags, build_env):
    source.write_text(fixture.lstrip(), encoding="utf-8")
    for bits, run in ((32, run_raw_rv32_kernel), (64, run_raw_rv64_kernel)):
        for mode, profile in (("development", []), ("release", ["--release"])):
            image = work / f"rv{bits}-{mode}.raw"
            cmd = [
                str(qq), "build", *profile, "-t", f"riscv{bits}-raw",
                "--freestanding", *(["--verify-output"] if bits == 32 else []), *extra_flags, "-o", str(image), str(source),
            ]
            subprocess.run(cmd, check=True, timeout=60, env=build_env)
            alignment = dict(aligned_reads=True, aligned_writes=True)
            result = run(image, **alignment) if bits == 32 else run(image, require_return=True, **alignment)
            expected = (b"", 7) if bits == 32 else b""
            assert result == expected, result
            print(f"PASS RV{bits} {mode} {label}")


def run_linux(qq, work, fixture, label, build_env):
    source = work / "linux.qq"
    source.write_text(fixture.lstrip(), encoding="utf-8")
    for mode, flags in (("development", []), ("release", ["--release"])):
        image = work / f"rv64-{mode}-linux"
        cmd = [str(qq), "build", *flags, "--verify-output", "-t", "riscv64-linux", "-o", str(image), str(source)]
        subprocess.run(cmd, check=True, timeout=60, env=build_env)
        result = run_elf_rv64(image, aligned_reads=True, aligned_writes=True)
        assert result == (7, b"", b""), result
        print(f"PASS RV64 Linux {mode} {label}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not HAS_UNICORN:
        parser.error("Unicorn with RISC-V support is required")

    build_env = dict(os.environ, QQ_STD=str(ROOT / "std"))
    qq = args.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq_rv_packed_scalar_") as temporary:
        work = Path(temporary)
        run_linux(qq, work, OPTIONAL_AGGREGATES, "packed optional records", build_env)
        run_matrix(
            qq, work, work / "optional.qq", OPTIONAL_AGGREGATES, "packed optional records",
            ["--stack-limit", "4096"], build_env,
        )
        run_linux(qq, work, FLOAT_FIELDS, "packed floating-point fields", build_env)
        run_linux(qq, work, SOURCE, "packed scalar and pointer payloads", build_env)
        run_linux(qq, work, FIELD_STORES, "packed array copies", build_env)
        run_linux(qq, work, AGGREGATES, "packed record copies and clears", build_env)
        run_matrix(
            qq, work, work / "packed.qq", SOURCE, "packed scalar, pointer and aligned controls",
            ["--stack-limit", "4096"], build_env,
        )
        run_matrix(
            qq, work, work / "fields.qq", ORDINARY_FIELDS, "ordinary fields near and far from the frame pointer",
            ["--stack-limit", "4096"], build_env,
        )
        run_matrix(
            qq, work, work / "calls.qq", CALL_SOURCE, "packed direct, indirect and interface returns",
            [], build_env,
        )
        run_matrix(
            qq, work, work / "dispatch.qq", DISPATCH, "live interface methods and optional results",
            [], build_env,
        )
        run_matrix(
            qq, work, work / "stores.qq", FIELD_STORES, "packed field assignments and updates",
            ["--stack-limit", "4096"], build_env,
        )


if __name__ == "__main__":
    main()
