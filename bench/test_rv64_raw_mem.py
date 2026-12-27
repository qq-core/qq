#!/usr/bin/env python3
"""Check overlap, bounds, and access alignment of raw and Linux RV64 byte primitives."""

import argparse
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
                flags += ["--verify-output", "--receipt", receipt] if hosted else [
                    "--freestanding", "--stack-limit", "4096"
                ]
                subprocess.run([args.qq.resolve(), "build", *flags, "-t", target, "-o", image, source],
                               check=True, timeout=40, env=dict(os.environ, QQ_STD=str(ROOT / "std")))
                if hosted:
                    assert json.loads(receipt.read_text())["backend_verified"]
                    result = run_elf_rv64(image, aligned_reads=True, aligned_writes=True)
                    assert result == (0, b"", b""), (image.name, result)
                else:
                    assert run_raw_rv64_kernel(
                        image, require_return=True, aligned_reads=True, aligned_writes=True
                    ) == b""
                print(f"PASS {target} {profile} copies and clears use aligned accesses across 2752 cases")


if __name__ == "__main__":
    main()
