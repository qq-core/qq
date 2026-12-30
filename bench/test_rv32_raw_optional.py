#!/usr/bin/env python3
"""Verify and boot RV32 optional results across direct and indirect calls."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from direct_host import unique_fields
from test_rv32_raw_entry import MAX, ROOT, WFI, observe
from verify_receipts import check_receipt_schema

TARGET = "riscv32-raw"
SIGNED = 1 << 63
CARRY = (0x12345678FFFFFFFF, 0x1234567900000000)
INFALLIBLE = ((0, 0x4321), (17, 18), CARRY, (MAX, 0))
CHECKED_MUL = (
    (0, 0), (21, 42), (MAX - 6, MAX - 13), (0xFFFFFFFF, 0x1FFFFFFFE),
    (0xC000000000000000, SIGNED), (0x3FFFFFFFFFFFFFFF, SIGNED - 2),
    (0x4000000000000000, 7), (0xBFFFFFFFFFFFFFFF, 7),
)
WIDE_RETURN = ((0, 7), (41, 0x1122334400000040))
FALLIBLE = (
    (0, 0x4321), (1, 0x4312), (4, 0), (17, 18), CARRY,
    (SIGNED | 2, 0x4322), (SIGNED | 3, MAX - 54), (SIGNED | 4, 0), (SIGNED | 17, MAX - 16),
)


def check(compiler, emulator, work, fixture, cases, indirect):
    source = ROOT / "bench" / "fixtures" / f"{fixture}.qq"
    plain, image, receipt = (work / name for name in ("plain.bin", "optional.bin", "optional.json"))
    for profile in ("debug", "release"):
        cmd = [compiler, "build", "--freestanding", "-t", TARGET, f"--{profile}"]
        subprocess.run([*cmd, "-o", plain, source], check=True, timeout=30)
        subprocess.run([*cmd, "--verify-output", "--receipt", receipt, "-o", image, source], check=True, timeout=30)
        if plain.read_bytes() != image.read_bytes():
            raise AssertionError(f"{profile}: verification changed the RV32 optional image")
        report = json.loads(receipt.read_bytes(), object_pairs_hook=unique_fields)
        check_receipt_schema(report, image, TARGET, True)
        if (report["release"], report["reachable_extern_count"], report["verified_syscalls"],
                report["verified_indirect_calls"]) != (profile == "release", 0, 0, indirect):
            raise AssertionError(f"{profile}: unexpected RV32 optional receipt {report}")
        if emulator:
            for n, expect in cases:
                _, opcode, regs = observe(emulator, image, work, n, False)
                actual = regs["a0"] | (regs["a1"] << 32)
                if (opcode, actual) != (WFI, expect):
                    raise AssertionError(f"{fixture} {profile}: optional result for {n:#x} "
                                         f"expected {expect:#x}, got {regs}")
            print(f"PASS {profile} QEMU {fixture} with {len(cases)} inputs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    emulator = shutil.which("qemu-system-riscv32")
    if not emulator:
        if args.require_emu:
            parser.error("qemu-system-riscv32 is required")
        print("SKIP RV32 QEMU boot, qemu-system-riscv32 unavailable")
    os.environ["QQ_STD"] = str(ROOT / "std")
    with TemporaryDirectory(prefix="qq-rv32-raw-optional-") as work:
        qq = args.qq.resolve()
        check(qq, emulator, Path(work), "rv32_optional_checked_mul", CHECKED_MUL, 0)
        check(qq, emulator, Path(work), "rv32_optional_result", INFALLIBLE, 1)
        check(qq, emulator, Path(work), "rv32_fallible_optional", FALLIBLE, 0)
        check(qq, emulator, Path(work), "rv32_wide_optional_return", WIDE_RETURN, 0)


if __name__ == "__main__":
    main()
