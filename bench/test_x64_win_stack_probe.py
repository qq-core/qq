#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check Win64 stack growth on verified images with small and large local frames."""
import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

import emu_smoke
from direct_host import direct_runner
from test_verify_programs import verify
from verify_receipts import build_probe

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "bench/fixtures/x64_win_stack_probe.qq"
TARGET = "x86_64-windows"
PAGE = 4096
FRAMES = ((3072, 0), (4096, 1), (12288, 3))
EXPECTED = (47, f"{(56 << 16) | (68 << 8) | 100}\n".encode(), b"")


@dataclass
class StackUse:
    initial: int = 0
    low: int = 0
    pages: int = 0


def guarded_stack(uc, stack):
    from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_READ_UNMAPPED, UC_HOOK_MEM_WRITE, UC_HOOK_MEM_WRITE_UNMAPPED
    from unicorn.x86_const import UC_X86_REG_RSP

    sp = stack.initial = stack.low = uc.reg_read(UC_X86_REG_RSP)
    regions = [(lo, hi, prot) for lo, hi, prot in uc.mem_regions() if lo <= sp <= hi]
    if len(regions) != 1:
        raise ValueError("could not find the initial Win64 stack mapping")
    base, end, prot = regions[0]
    committed = sp & -PAGE
    if committed <= base:
        raise ValueError("no room for Win64 stack growth in the emulator")
    # Leave only the initial stack page available below the entry pointer.
    uc.mem_unmap(base, committed - base)

    def grow(uc, _access, address, size, _value, _data):
        nonlocal committed
        page = address & -PAGE
        if page < base or page != committed - PAGE or address + size - 1 > end:
            return False
        stack.pages += 1
        uc.mem_map(page, PAGE, prot)
        committed = page
        return True

    def observe(uc, _access, _address, _size, _value, _data):
        stack.low = min(stack.low, uc.reg_read(UC_X86_REG_RSP))

    uc.hook_add(UC_HOOK_MEM_READ_UNMAPPED | UC_HOOK_MEM_WRITE_UNMAPPED, grow)
    uc.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, observe, begin=base, end=end)


def run_guarded(binary):
    stack = StackUse()
    emulator = emu_smoke.Uc

    def observed_emulator(*args, **kwargs):
        uc = emulator(*args, **kwargs)
        start = uc.emu_start

        def start_guarded(*args, **kwargs):
            # The PE loader has initialized the stack by the first emulation call.
            guarded_stack(uc, stack)
            uc.emu_start = start
            return start(*args, **kwargs)

        uc.emu_start = start_guarded
        return uc

    with patch.object(emu_smoke, "Uc", observed_emulator):
        return emu_smoke.run_pe64(binary), stack


def check(qq, work):
    direct = direct_runner("x86_64-linux", ROOT) == ()
    probe = build_probe(qq, ROOT, work, os.environ, direct=direct)
    template = SOURCE.read_text(encoding="utf-8")
    marker = f"byte[{FRAMES[0][0]}]"
    if template.count(marker) != 1:
        raise ValueError("expected one Win64 frame size in the fixture")
    for frame, expected_pages in FRAMES:
        source = work / f"frame_{frame}.qq"
        source.write_text(template.replace(marker, f"byte[{frame}]"), encoding="utf-8")
        for release in (False, True):
            profile = "release" if release else "dev"
            binary = work / f"{source.stem}_{profile}.exe"
            verify(qq, source, TARGET, output=binary, probe=probe, release=release)
            result, stack = run_guarded(binary)
            if result != EXPECTED:
                raise ValueError(f"{binary.name} expected {EXPECTED!r}, got {result!r}")
            used = stack.initial - stack.low
            if stack.pages != expected_pages or used < frame:
                raise ValueError(f"{binary.name} expected {expected_pages} stack pages and at least {frame} bytes, "
                                 f"got {stack.pages} stack pages and {used} bytes")
            print(f"PASS Win64 {profile} frame {frame} grew by {stack.pages} pages and used {used} bytes", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not emu_smoke.HAS_UNICORN:
        parser.error("the Unicorn Python package is required to exercise Win64 stack probes")
    os.environ["QQ_STD"] = str(ROOT / "std")
    with tempfile.TemporaryDirectory(prefix="qq-win-stack-") as name:
        check(args.qq.resolve(), Path(name))


if __name__ == "__main__":
    main()
