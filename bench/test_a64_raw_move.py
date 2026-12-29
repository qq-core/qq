#!/usr/bin/env python3
"""Check raw AArch64 aggregate moves with strict alignment and SIMD disabled."""

import argparse
import os
from pathlib import Path
import struct
import subprocess
import tempfile

from unicorn import UC_ARCH_ARM64, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
from unicorn import UC_MEM_READ, UC_MODE_ARM, Uc, arm64_const as arm

ROOT = Path(__file__).resolve().parents[1]
WIDTHS = (3, 7, 16, 17, 24, 32, 33, 128, 129, 136)
PAGE = 0x1000
STACK = 0x0100_0000
RETURN = 0x0200_0000
DATA = 0x0300_0000
ARGS = 0x0400_0000
ORIGINAL = bytes((31*i + i//64 + 7) & 255 for i in range(PAGE))


def program():
    types = [f"struct Row{n}: buf byte[{n}]" for n in WIDTHS]
    body = [
        "main() int uses mem:",
        " trust:",
        f"  n = load({ARGS} as const *uint)",
        f"  s = load({ARGS + 8} as const *uint)",
        f"  d = load({ARGS + 16} as const *uint)",
    ]
    for i, n in enumerate(WIDTHS):
        key = "if" if i == 0 else "elif"
        body.append(f"  {key} n == {n}: store(d as *Row{n}, load(s as const *Row{n}))")
    return "\n".join([*types, *body, " return 7", ""])


def check(image, n, src, dst):
    label = f"{n} bytes, source +{src}, destination +{dst}"
    mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    mu.mem_map(0, (len(image) + PAGE - 1) & -PAGE)
    mu.mem_write(0, image)
    mu.mem_map(STACK, 4*PAGE)
    mu.mem_map(RETURN, PAGE)
    mu.mem_map(DATA, PAGE)
    mu.mem_map(ARGS, PAGE)
    mu.mem_write(DATA, ORIGINAL)
    mu.mem_write(ARGS, struct.pack("<QQQ", n, DATA + src, DATA + dst))
    mu.reg_write(arm.UC_ARM64_REG_SP, STACK + 4*PAGE)
    mu.reg_write(arm.UC_ARM64_REG_LR, RETURN)
    mu.reg_write(arm.UC_ARM64_REG_CPACR_EL1, 0)

    # Unicorn permits some operations that a freestanding system can trap.
    def check_code(_uc, pc, _size, _user):
        insn = struct.unpack_from("<I", image, pc)[0]
        group = (insn >> 25) & 15
        fp = (group & 7) == 7
        vector_memory = (group & 5) == 4 and (insn & (1 << 26)) != 0
        if fp or vector_memory:
            raise AssertionError(f"{label}: FP/SIMD instruction {insn:#010x} at {pc:#x}")

    def check_memory(_uc, kind, addr, size, _value, _user):
        base = DATA + (src if kind == UC_MEM_READ else dst)
        action = "read" if kind == UC_MEM_READ else "write"
        if not (base <= addr and addr + size <= base + n):
            raise AssertionError(f"{label}: {action} past payload at {addr:#x}")
        if not (addr % size == 0):
            raise AssertionError(f"{label}: unaligned {size}-byte {action} at {addr:#x}")

    mu.hook_add(UC_HOOK_CODE, check_code)
    mu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, check_memory, begin=DATA, end=DATA + PAGE - 1)
    mu.emu_start(0, RETURN, timeout=1_000_000, count=20_000)
    if not (mu.reg_read(arm.UC_ARM64_REG_PC) == RETURN and mu.reg_read(arm.UC_ARM64_REG_X0) == 7):
        raise AssertionError(label)
    expected = ORIGINAL[:dst] + ORIGINAL[src:src+n] + ORIGINAL[dst+n:]
    actual = mu.mem_read(DATA, PAGE)
    if not (actual == expected):
        raise AssertionError(f"{label}: incorrect copy or modified canary")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_a64_raw_move_") as temp:
        source = Path(temp) / "move.qq"
        source.write_text(program(), encoding="utf-8")
        binary = source.with_suffix(".raw")
        for mode in ("dev", "release"):
            flags = ["--release"] if mode == "release" else []
            cmd = [args.qq.resolve(), "build", "-t", "aarch64-raw", "--freestanding",
                   "--stack-limit", "4096", *flags, "-o", binary, source]
            subprocess.run(cmd, cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")), timeout=60, check=True)
            image = binary.read_bytes()
            count = 0
            for n in WIDTHS:
                edge = PAGE - n
                for src, dst in ((64, 64), (64, 65), (65, 64), (64, 72), (72, 64), (64, edge), (edge, 64)):
                    check(image, n, src, dst)
                    count += 1
            print(f"aarch64-raw {mode} passed {count} strictly aligned, SIMD-free aggregate moves")


if __name__ == "__main__":
    main()
