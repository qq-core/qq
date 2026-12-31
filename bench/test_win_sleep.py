#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check the Win64 Sleep arguments without waiting on the host clock."""
from __future__ import annotations

import argparse
from itertools import zip_longest
import os
from pathlib import Path
import struct
import subprocess
import tempfile
from unittest.mock import patch

import emu_smoke

ROOT = Path(__file__).resolve().parents[1]
MAX_WAIT = 0xFFFF_FFFE
SOURCE = '''import std/time

main() int uses sync:
 time.sleep(time.from_ns(0))
 time.sleep_us(0)
 time.sleep_ms(0)
 sleep_ns(0)
 time.sleep(time.from_ns(1))
 time.sleep_us(999)
 time.sleep_us(1999)
 time.sleep_ms(2)
 time.sleep_us(2001)
 time.sleep_ms(0xffff_fffe)
 time.sleep(time.from_ns(0xffff_fffe*1_000_000+1))
 time.sleep_ms(0x1_ffff_fffc)
 time.sleep_ms(0xffff_ffff_ffff_ffff)
 0
'''


def import_slot(uc, binary: Path, dll: str, symbol: str) -> int:
    # Reuse the smoke runner's mapped image after it resolves the imports.
    header = binary.read_bytes()
    opt = struct.unpack_from("<I", header, 0x3C)[0] + 24
    base = struct.unpack_from("<Q", header, opt + 24)[0]
    imports = emu_smoke._pe_imports(binary)
    index = list(imports).index(dll)
    slot = imports[dll].index(symbol)
    directory = struct.unpack_from("<I", header, opt + 120)[0]
    iat = int.from_bytes(uc.mem_read(base + directory + 20 * index + 16, 4), "little")
    return base + iat + 8 * slot


def run_with_stubs(binary: Path, stubs) -> tuple[int, bytes, bytes]:
    from unicorn import UC_HOOK_CODE

    new_emulator = emu_smoke.Uc

    def observed_emulator(*args, **kwargs):
        uc = new_emulator(*args, **kwargs)
        start = uc.emu_start

        def start_observing(*args, **kwargs):
            addr = 0x5000_0000
            uc.mem_map(addr, 0x1000)
            for (dll, symbol), record in stubs.items():
                uc.mem_write(addr, b"\xc3")
                uc.mem_write(import_slot(uc, binary, dll, symbol), struct.pack("<Q", addr))
                uc.hook_add(UC_HOOK_CODE, record, begin=addr, end=addr)
                addr += 16
            uc.emu_start = start
            return start(*args, **kwargs)

        uc.emu_start = start_observing
        return uc

    with patch.object(emu_smoke, "Uc", observed_emulator):
        return emu_smoke.run_pe64(binary)


def trace_sleep(binary: Path, limit: int) -> list[int]:
    from unicorn import x86_const as reg

    calls: list[int] = []

    def record(uc, _addr, _size, _data):
        calls.append(uc.reg_read(reg.UC_X86_REG_RCX) & 0xFFFF_FFFF)
        if len(calls) > limit:
            raise AssertionError("Windows sleep called more times than expected")
        # A Win64 callee may write its argument home area and volatile registers.
        stack = uc.reg_read(reg.UC_X86_REG_RSP)
        if stack % 16 != 8:
            raise AssertionError(f"Sleep call {len(calls)} has an unaligned Win64 stack")
        uc.mem_write(stack + 8, bytes([0xA5]) * 32)
        for r in (reg.UC_X86_REG_RAX, reg.UC_X86_REG_RCX, reg.UC_X86_REG_RDX,
                  reg.UC_X86_REG_R8, reg.UC_X86_REG_R9, reg.UC_X86_REG_R10, reg.UC_X86_REG_R11):
            uc.reg_write(r, 0)

    result = run_with_stubs(binary, {("kernel32.dll", "Sleep"): record})
    if result != (0, b"", b""):
        raise AssertionError((binary, result))
    return calls


def check(qq: Path, std: Path, work: Path) -> None:
    ns_max = (1 << 64) - 1
    full, tail = divmod((ns_max + 999_999) // 1_000_000, MAX_WAIT)
    expected = [0, 1, 1, 2, 2, 3, MAX_WAIT, MAX_WAIT, 1, MAX_WAIT, MAX_WAIT]
    expected += [MAX_WAIT] * full + [tail]
    src = work / "sleep.qq"
    src.write_text(SOURCE, encoding="ascii")
    for mode, flags in (("checked", []), ("release", ["--release"])):
        binary = work / f"sleep-{mode}.exe"
        subprocess.run([qq, "build", "-t", "x86_64-windows", *flags, "--verify-output", "-o", binary, src],
                       env=dict(os.environ, QQ_STD=str(std), QQ_NO_CACHE="1"), check=True, timeout=60)
        calls = trace_sleep(binary, len(expected))
        for i, (got, want) in enumerate(zip_longest(calls, expected), 1):
            if got != want:
                raise AssertionError(f"{mode} Sleep call {i} used {got} ms, expected {want} ms")
        print(f"PASS {mode} Win64 sleep with {len(calls)} emulated calls")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    if not emu_smoke.HAS_UNICORN:
        parser.error("the Unicorn Python package is required to run the Win64 machine code")
    with tempfile.TemporaryDirectory(prefix="qq-win-sleep.") as tmp:
        check(args.qq.resolve(), args.std.resolve(), Path(tmp))
