#!/usr/bin/env python3
"""Check optional scalar accesses through packed RISC-V fields."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from emu_smoke import HAS_UNICORN, run_raw_rv32_kernel, run_raw_rv64_kernel

ROOT = Path(__file__).resolve().parents[1]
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


def run_matrix(qq, work, source, fixture, label, extra_flags, build_env):
    source.write_text(fixture.lstrip(), encoding="utf-8")
    for bits, run in ((32, run_raw_rv32_kernel), (64, run_raw_rv64_kernel)):
        for mode, profile in (("development", []), ("release", ["--release"])):
            image = work / f"rv{bits}-{mode}.raw"
            cmd = [
                str(qq), "build", *profile, "-t", f"riscv{bits}-raw",
                "--freestanding", *extra_flags, "-o", str(image), str(source),
            ]
            subprocess.run(cmd, check=True, timeout=60, env=build_env)
            alignment = dict(aligned_reads=True, aligned_writes=True)
            result = run(image, **alignment) if bits == 32 else run(image, require_return=True, **alignment)
            expected = (b"", 7) if bits == 32 else b""
            assert result == expected, result
            print(f"PASS RV{bits} {mode} {label}")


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
        run_matrix(
            qq, work, work / "packed.qq", SOURCE, "packed scalar, pointer and aligned controls",
            ["--stack-limit", "4096"], build_env,
        )
        run_matrix(
            qq, work, work / "calls.qq", CALL_SOURCE, "packed direct, indirect and interface returns",
            [], build_env,
        )


if __name__ == "__main__":
    main()
