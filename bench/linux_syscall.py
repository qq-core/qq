# SPDX-License-Identifier: Apache-2.0
"""Run direct Linux images with scripted syscall results."""
import argparse
from pathlib import Path
import tempfile

import emu_smoke as emu

ROOT = Path(__file__).resolve().parents[1]
MASK = (1 << 64) - 1

# Use the common Arm64 and RV64 numbers in the shared syscall handler.
X64_CALLS = {
    1: 64, 3: 57, 5: 80, 7: 73, 9: 222, 10: 226, 11: 215, 13: 134, 21: 21, 41: 198, 42: 203, 55: 209, 56: 220,
    60: 93, 131: 132, 202: 98, 228: 113, 231: 94, 257: 56, 258: 34, 262: 79, 263: 35,
}


def emulate(image, target, handle):
    if target == "x86_64-linux":
        from unicorn import UC_HOOK_INSN

        x86 = emu.x86c
        cpu = emu.Uc(emu.UC_ARCH_X86, emu.UC_MODE_64)
        machine, stack = "EM_X86_64", x86.UC_X86_REG_RSP
        args = (x86.UC_X86_REG_RDI, x86.UC_X86_REG_RSI, x86.UC_X86_REG_RDX,
                x86.UC_X86_REG_R10, x86.UC_X86_REG_R8, x86.UC_X86_REG_R9)

        def syscall(uc, _data):
            nr = uc.reg_read(x86.UC_X86_REG_RAX)
            if nr not in X64_CALLS:
                raise RuntimeError(f"unexpected {target} syscall {nr}")
            # The instruction hook omits the two registers clobbered by SYSCALL.
            uc.reg_write(x86.UC_X86_REG_RCX, uc.reg_read(x86.UC_X86_REG_RIP) + 2)
            uc.reg_write(x86.UC_X86_REG_R11, uc.reg_read(x86.UC_X86_REG_EFLAGS))
            result = handle(uc, X64_CALLS[nr], *(uc.reg_read(r) for r in args))
            uc.reg_write(x86.UC_X86_REG_RAX, result & MASK)

        cpu.hook_add(UC_HOOK_INSN, syscall, None, 1, 0, x86.UC_X86_INS_SYSCALL)
    else:
        if target == "aarch64-linux":
            arm = emu.a64c
            cpu = emu.Uc(emu.UC_ARCH_ARM64, emu.UC_MODE_ARM)
            machine, stack, number, trap = "EM_AARCH64", arm.UC_ARM64_REG_SP, arm.UC_ARM64_REG_X8, 2
            args = (arm.UC_ARM64_REG_X0, arm.UC_ARM64_REG_X1, arm.UC_ARM64_REG_X2,
                    arm.UC_ARM64_REG_X3, arm.UC_ARM64_REG_X4, arm.UC_ARM64_REG_X5)
        elif target == "riscv64-linux":
            rv = emu.rvc
            cpu = emu.Uc(emu.UC_ARCH_RISCV, emu.UC_MODE_RISCV64)
            machine, stack, number, trap = "EM_RISCV", rv.UC_RISCV_REG_SP, rv.UC_RISCV_REG_A7, 8
            args = (rv.UC_RISCV_REG_A0, rv.UC_RISCV_REG_A1, rv.UC_RISCV_REG_A2,
                    rv.UC_RISCV_REG_A3, rv.UC_RISCV_REG_A4, rv.UC_RISCV_REG_A5)
        else:
            raise ValueError(f"unsupported target {target}")

        def interrupt(uc, irq, _data):
            if irq != trap:
                raise RuntimeError(f"unexpected {target} interrupt {irq}")
            result = handle(uc, uc.reg_read(number), *(uc.reg_read(r) for r in args))
            uc.reg_write(args[0], result & MASK)

        cpu.hook_add(emu.UC_HOOK_INTR, interrupt)

    entry, sp, _ = emu._map_linux64(cpu, image, machine, [b"fixture"], ())
    cpu.reg_write(stack, sp)
    cpu.emu_start(entry, 0, count=100_000)


def run(check, description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    if not emu.HAS_UNICORN:
        parser.error("the Unicorn Python package is required to run the Linux fixtures")
    with tempfile.TemporaryDirectory(prefix="qq-linux-syscall-") as tmp:
        check(args.qq.resolve(), args.std.resolve(), Path(tmp))
