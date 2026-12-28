#!/usr/bin/env python3
"""Check temporary match subject cleanup on RISC-V Linux and raw targets."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from test_rv32_raw_entry import EBREAK, INPUT, WFI, observe

ROOT = Path(__file__).resolve().parents[1]
LINUX = """\
mut trace=0
struct Leaf: n uint
Leaf.close() uses state: trace=trace*10+n
observe(left bool) uint uses state:
 defer: trace=trace*10+4
 return match (if left: Leaf{3} else: Leaf{5}):
  _: trace
main() uses state io:
 print_u(observe(arg(1)=="left"))
 named=Leaf{7}
 print_u(match named: _: trace)
 print_u(named.n)
"""
RAW = """\
struct Leaf: n uint
Leaf.close() uses panic: assert(n==9)
make(n uint) Leaf: Leaf{{n}}
main() uint uses mem panic:
 n=load({input_addr:#x} as const *uint)
 match make(n):
  _: 31
"""


def gate(compiler, work):
    linux, raw = work / "linux.qq", work / "raw.qq"
    linux.write_text(LINUX, encoding="utf-8")
    raw.write_text(RAW.format(input_addr=INPUT), encoding="utf-8")
    for profile in ("debug", "release"):
        build = [compiler, "build", f"--{profile}", "--verify-output", "-t"]
        elf = work / "match.elf"
        subprocess.run([*build, "riscv64-linux", "-o", elf, linux], check=True, timeout=60)
        if runner := shutil.which("qemu-riscv64"):
            cases = (("left", "3\n34\n7\n"), ("right", "5\n54\n7\n"))
            for side, expected in cases:
                result = subprocess.run([runner, elf, side], capture_output=True, text=True, check=True, timeout=30)
                if (result.stdout, result.stderr) != (expected, ""):
                    raise AssertionError((profile, side, expected, result))
        else:
            print("SKIP RV64 execution, qemu-riscv64 unavailable")
        image = work / "match.bin"
        subprocess.run([*build, "riscv32-raw", "--freestanding", "-o", image, raw], check=True, timeout=60)
        if runner := shutil.which("qemu-system-riscv32"):
            for value, expected in ((9, (WFI, 31)), (1, (EBREAK, 1))):
                _, opcode, regs = observe(runner, image, work, value, False)
                if (opcode, regs["a0"]) != expected:
                    raise AssertionError((profile, value, expected, opcode, regs))
        else:
            print("SKIP RV32 execution, qemu-system-riscv32 unavailable")
        print(f"PASS {profile} verified RISC-V match images and all available runtime checks")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    if args.require_emu and not all(shutil.which(tool) for tool in ("qemu-riscv64", "qemu-system-riscv32")):
        parser.error("qemu-riscv64 and qemu-system-riscv32 are required")
    os.environ.update(QQ_HOME=str(ROOT), QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-riscv-match-cleanup-") as work:
        gate(args.qq.resolve(), Path(work))


if __name__ == "__main__":
    main()
