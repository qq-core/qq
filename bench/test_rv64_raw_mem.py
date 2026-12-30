#!/usr/bin/env python3
"""Check overlap, bounds, and access alignment of raw and Linux RV64 byte primitives."""

import argparse
import errno
import json
import os
from pathlib import Path
import subprocess
import tempfile

from emu_smoke import HAS_UNICORN, run_elf_rv64, run_raw_rv64_kernel

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """
byte_at(i uint) byte: (i * 71 + 13) as byte

reset(b []byte):
 for i..b.len: b[i] = byte_at(i)

test_copy(buf []byte, to, from, n uint) uses mem:
 low = if to < from: to else: from
 high = if to < from: from else: to
 start = low - 8
 dst = to - start
 src = from - start
 b = buf[start..high + n + 8]
 reset(b)
 memcpy(b.ptr + dst, b.ptr + src, n)
 for i..b.len:
  want = if i >= dst && i < dst + n: src + (i - dst) else: i
  assert(b[i] == byte_at(want))

test_clear(buf []byte, off, n uint) uses mem:
 b = buf[off - 8..off + n + 8]
 reset(b)
 memzero(b.ptr + 8, n)
 for i..b.len:
  assert(b[i] == (if i >= 8 && i < 8 + n: 0 else: byte_at(i)))

main() uses mem:
 b byte[240]
 for residue..8:
  s = 8 + residue
  for n in [0, 1, 7, 8, 9, 23, 24, 25, 31, 32, 33, 47, 48, 49, 64, 65, 95, 96, 97]:
   test_copy(b[..], s, s, n)
   for gap in 1..=8:
    test_copy(b[..], s, s + gap, n)
    test_copy(b[..], s + gap, s, n)
   test_clear(b[..], s, n)
  test_copy(b[..], s, s + 112, 97)
  test_copy(b[..], s + 112, s, 97)
"""


BYTE_LANES = """
byte_at(i uint) byte: (i * 71 + 13) as byte

little_word(p *byte, i uint) word uses mem:
 trust:
  ((p[i] as word) | ((p[i + 1] as word) << 8) |
   ((p[i + 2] as word) << 16) | ((p[i + 3] as word) << 24))

big_uint(p *byte) uint uses mem:
 trust:
  (((p[0] as uint) << 56) | ((p[1] as uint) << 48) |
   ((p[2] as uint) << 40) | ((p[3] as uint) << 32) |
   ((p[4] as uint) << 24) | ((p[5] as uint) << 16) |
   ((p[6] as uint) << 8) | (p[7] as uint))

expected_word(start uint) word:
 n word
 for i..4: n |= (byte_at(start + i) as word) << (i * 8)
 n

main() uses mem:
 b byte[24]
 for i..b.len: b[i] = byte_at(i)
 for residue..8:
  start = 8 + residue
  wide = 0
  for i..8: wide = (wide << 8) | (byte_at(start + i) as uint)
  assert(little_word(b.ptr, start) == expected_word(start))
  assert(big_uint(b.ptr + start) == wide)
 from_eight = ((b[8] as word) | ((b[9] as word) << 8) |
   ((b[10] as word) << 16) | ((b[11] as word) << 24))
 from_nine = ((b[9] as word) | ((b[10] as word) << 8) |
   ((b[11] as word) << 16) | ((b[12] as word) << 24))
 assert(from_eight == expected_word(8) && from_nine == expected_word(9))
"""


def check_raw_image(image):
    output = run_raw_rv64_kernel(image, require_return=True, aligned_reads=True, aligned_writes=True)
    if output != b"":
        raise AssertionError(f"{image.name}: unexpected UART output {output!r}")


def check_raw_byte_lanes(qq, directory, profile, flags):
    source = directory / "byte_lanes.qq"
    image = directory / f"byte-lanes-{profile}"
    source.write_text(BYTE_LANES, encoding="utf-8")
    subprocess.run([qq, "build", *flags, "-t", "riscv64-raw", "-o", image, source],
                   check=True, timeout=40, env=dict(os.environ, QQ_STD=str(ROOT / "std")))
    check_raw_image(image)
    print(f"PASS riscv64-raw {profile} byte-lane reads on all eight address residues")


REALLOC = """
main() uses alloc mem panic:
 // The header-only and full-page requests can share one mapping.
 free(alloc(0))
 free(alloc(4080))
 // The header and first payload exactly fill seventeen pages.
 n = 17 * 4096 - 16
 p = alloc(n)
 // Repopulate the spare after the first mapping retry.
 free(alloc(16))
 for i..n: p[i] = (i * 71 + i / 257) as byte
 q = realloc(p, n + 1)
 for i..n: assert(q[i] == (i * 71 + i / 257) as byte)
 q[n] = 23
 q[n - 1] = q[n]
 r = realloc(q, n)
 assert(r[n - 1] == 23)
 free(r)
"""


def check_realloc(qq, directory, profile, flags):
    source = directory / "realloc.qq"
    image = directory / f"realloc-{profile}"
    source.write_text(REALLOC, encoding="utf-8")
    subprocess.run([qq, "build", *flags, "--verify-output", "-t", "riscv64-linux", "-o", image, source],
                   check=True, timeout=40, env=dict(os.environ, QQ_STD=str(ROOT / "std")))
    small, large = 17 * 4096, 18 * 4096
    mappings, attempts, releases = [], [], []

    def pressure(uc, nr, base, length, size):
        if nr == 222:
            mappings.append(length)
            if length == small and mappings.count(small) == 1:
                return errno.ENOMEM
        if nr == 216:
            attempts.append((base, length, size))
            return errno.ENOMEM
        if nr == 215:
            releases.append((base, length))
            uc.mem_unmap(base, length)

    result = run_elf_rv64(image, map_step=pressure, aligned_reads=True, aligned_writes=True)
    # Mapping and growing each release a spare and retry once before the copy.
    # A failed shrink keeps the full mapping.
    sizes = [(old, new) for _, old, new in attempts]
    if (result != (0, b"", b"") or mappings != [4096, small, small, 4096, large]
            or sizes != [(small, large), (small, large), (large, small)]
            or attempts[0] != attempts[1] or attempts[1][0] == attempts[2][0]
            or [size for _, size in releases[:2]] != [4096, 4096]
            or releases[2:] != [(base, length) for base, length, _ in attempts[1:]]):
        raise AssertionError((image.name, result, mappings, attempts, releases))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not HAS_UNICORN:
        parser.error("Unicorn with RISC-V support is required")
    with tempfile.TemporaryDirectory(prefix="qq_rv64_mem_") as temporary:
        directory = Path(temporary)
        source = directory / "mem.qq"
        source.write_text(PROGRAM, encoding="utf-8")
        for target in ("riscv64-linux", "riscv64-raw"):
            for profile in ("dev", "release"):
                image = directory / f"{target}-{profile}"
                receipt = image.with_suffix(".json")
                flags = ["--release"] if profile == "release" else []
                hosted = target == "riscv64-linux"
                if hosted:
                    check_realloc(args.qq.resolve(), directory, profile, flags)
                flags += ["--verify-output", "--receipt", receipt] if hosted else [
                    "--freestanding", "--stack-limit", "4096"
                ]
                subprocess.run([args.qq.resolve(), "build", *flags, "-t", target, "-o", image, source],
                               check=True, timeout=40, env=dict(os.environ, QQ_STD=str(ROOT / "std")))
                if hosted:
                    if json.loads(receipt.read_text(encoding="utf-8"))["backend_verified"] is not True:
                        raise AssertionError(f"{image.name}: backend verification is missing")
                    result = run_elf_rv64(image, aligned_reads=True, aligned_writes=True)
                    if result != (0, b"", b""):
                        raise AssertionError(f"{image.name}: unexpected exit and output {result!r}")
                else:
                    check_raw_image(image)
                print(f"PASS {target} {profile} copies and clears use aligned accesses across 2752 cases")
                if not hosted:
                    check_raw_byte_lanes(args.qq.resolve(), directory, profile, flags)


if __name__ == "__main__":
    main()
