#!/usr/bin/env python3
"""Check overlap, bounds, and access alignment of freestanding RV64 byte primitives."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from emu_smoke import HAS_UNICORN, run_raw_rv64_kernel

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """
byte_at(i uint) byte: (i * 71 + 13) as byte

reset(b []byte):
 for i..b.len: b[i] = byte_at(i)

test_copy(b []byte, dst, src, n uint) uses mem:
 reset(b)
 memcpy(b.ptr + dst, b.ptr + src, n)
 for i..b.len:
  want = if i >= dst && i < dst + n: src + (i - dst) else: i
  assert(b[i] == byte_at(want))

test_clear(b []byte, off, n uint) uses mem:
 reset(b)
 memzero(b.ptr + off, n)
 for i..b.len:
  assert(b[i] == (if i >= off && i < off + n: 0 else: byte_at(i)))

main() uses mem:
 b byte[96]
 for residue..8:
  s = 8 + residue
  for n in [0, 1, 7, 8, 9, 31, 32, 33, 65]:
   test_copy(b[..], s, s, n)
   test_copy(b[..], s, s + 1, n)
   test_copy(b[..], s + 1, s, n)
   test_copy(b[..], s, s + 8, n)
   test_copy(b[..], s + 8, s, n)
   test_clear(b[..], s, n)
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not HAS_UNICORN:
        parser.error("Unicorn with RISC-V support is required")
    with tempfile.TemporaryDirectory(prefix="qq_rv64_raw_mem_") as temporary:
        directory = Path(temporary)
        source, image = directory / "mem.qq", directory / "mem.raw"
        source.write_text(PROGRAM, encoding="utf-8")
        subprocess.run([args.qq.resolve(), "build", "--release", "-t", "riscv64-raw",
                        "--freestanding", "--stack-limit", "4096",
                        "-o", image, source], check=True, timeout=40, env=dict(os.environ, QQ_STD=str(ROOT / "std")))
        assert run_raw_rv64_kernel(image, require_return=True, aligned_reads=True, aligned_writes=True) == b""
    print("PASS freestanding RV64 copies and clears use aligned accesses across 432 cases")


if __name__ == "__main__":
    main()
