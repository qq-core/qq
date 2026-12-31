#!/usr/bin/env python3
"""Check short writes to synchronous Windows handles in print and trap output."""

import argparse
from collections import deque
import os
from pathlib import Path
import struct
import tempfile

from unicorn import UC_HOOK_BLOCK, x86_const as reg

from direct_host import direct_runner, matches_target
from test_direct_print_write import EXPECTED, SOURCE
from test_win_sleep import ROOT, run_with_stubs
from verify_receipts import build_probe, replay_receipt

TARGET = "x86_64-windows"
LIMITS = """main() uses io:
 puts("")
 print_i(0x8000_0000_0000_0000 as int)
 print_u(0xffff_ffff_ffff_ffff)
 print_f(-1.7976931348623157e308)
"""
VALUES = b"\n-9223372036854775808\n18446744073709551615\n-1.79769313486232e+308\n"

# Enter the trap by branch with a live Winsock session and no network traffic.
POLL_TRAP = """main() int uses io net mem:
 n=poll_fds(0 as *int,0 as *uint,0 as *uint,0,0)
 1/n
"""


def check_cleanup(binary, expected):
    stack = deque(maxlen=2)
    boundary = None
    cleaned = 0

    def block(uc, _addr, _size, _data):
        stack.append(uc.reg_read(reg.UC_X86_REG_RSP))

    def startup(uc, _addr, _size, _data):
        uc.mem_write(uc.reg_read(reg.UC_X86_REG_RDX), b"\x02\x02")
        uc.reg_write(reg.UC_X86_REG_RAX, 0)
        uc.hook_add(UC_HOOK_BLOCK, block)

    def handle(uc, _addr, _size, _data):
        nonlocal boundary
        if uc.reg_read(reg.UC_X86_REG_RCX) & 0xffffffff != 0xfffffff4:
            raise AssertionError("expected the standard error handle")
        # The block before this stub starts at trap entry. Mark the first caller-owned word.
        boundary = stack[-2]
        uc.mem_write(boundary, b"\xa5" * 8)
        uc.reg_write(reg.UC_X86_REG_RAX, 2)

    def cleanup(uc, _addr, _size, _data):
        nonlocal cleaned
        sp = uc.reg_read(reg.UC_X86_REG_RSP)
        if sp % 16 != 8 or boundary is None or uc.mem_read(boundary, 8) != b"\xa5" * 8:
            raise AssertionError("Winsock cleanup crossed the trap frame boundary")
        uc.mem_write(sp + 8, bytes(32))
        uc.reg_write(reg.UC_X86_REG_RCX, 0)
        uc.reg_write(reg.UC_X86_REG_RAX, 0)
        cleaned += 1

    result = run_with_stubs(binary, {
        ("ws2_32.dll", "WSAStartup"): startup,
        ("kernel32.dll", "GetStdHandle"): handle,
        ("ws2_32.dll", "WSACleanup"): cleanup,
    })
    if cleaned != 1 or result != expected:
        raise AssertionError((binary.name, cleaned, result))


def simulate(binary, mode):
    streams = (bytearray(), bytearray())
    count = 0

    def write(uc, _addr, _size, _data):
        nonlocal count
        count += 1
        fd = uc.reg_read(reg.UC_X86_REG_RCX)
        ptr = uc.reg_read(reg.UC_X86_REG_RDX)
        n = uc.reg_read(reg.UC_X86_REG_R8) & 0xffffffff
        out = uc.reg_read(reg.UC_X86_REG_R9)
        sp = uc.reg_read(reg.UC_X86_REG_RSP)
        if sp % 16 != 8 or uc.mem_read(sp + 40, 8) != bytes(8):
            raise AssertionError("expected an aligned, synchronous WriteFile call")
        if fd not in (1, 2) or not 0 < n <= 64 or count > len(VALUES):
            raise AssertionError(f"unexpected WriteFile({fd}, {ptr}, {n}) on call {count}")
        if mode == "short":
            n = 1
        elif mode in ("zero", "error"):
            n = 0
        if n:
            streams[fd - 1].extend(uc.mem_read(ptr, n))
        # A failed call must stop even with a stale byte count and a nonzero high word.
        uc.mem_write(out, struct.pack("<I", 1 if mode == "error" else n))
        # The callee can overwrite its home area and the fifth argument.
        uc.mem_write(sp + 8, b"\xa5" * 40)
        for r in (reg.UC_X86_REG_RCX, reg.UC_X86_REG_RDX, reg.UC_X86_REG_R8,
                  reg.UC_X86_REG_R9, reg.UC_X86_REG_R10, reg.UC_X86_REG_R11):
            uc.reg_write(r, 0xa5a5a5a5a5a5a5a5)
        uc.reg_write(reg.UC_X86_REG_RAX, (1 << 32) | int(mode != "error"))

    status, stdout, stderr = run_with_stubs(binary, {("kernel32.dll", "WriteFile"): write})
    if stdout or stderr or count == 0:
        raise AssertionError(f"missed WriteFile calls in {binary.name}")
    return (status, *streams), count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", required=True, type=Path)
    qq = parser.parse_args().qq.resolve()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    cases = (
        ("poll", POLL_TRAP, (1, b"", b"qq trap 0x10\n")),
        ("output", SOURCE, (0, *EXPECTED)),
        ("limits", LIMITS, (0, VALUES, b"")),
        ("trap", "main() uses panic: trap()\n", (1, b"", b"qq trap 0x04\n")),
    )
    with tempfile.TemporaryDirectory(prefix="qq-win-print-") as tmp:
        work = Path(tmp).resolve()
        probe = build_probe(qq, ROOT, work, settings, direct=direct_runner("x86_64-linux", ROOT) == ())
        for name, text, expected in cases:
            source = work / f"{name}.qq"
            source.write_text(text, encoding="utf-8")
            for release in (False, True):
                binary = work / f"{name}-{release}.exe"
                replay_receipt(qq, probe, TARGET, source, binary, settings, release=release, cwd=ROOT)
                if not matches_target(binary.read_bytes(), TARGET):
                    raise AssertionError("expected a Windows x64 executable")
                if name == "poll":
                    check_cleanup(binary, expected)
                    continue
                for mode in ("full", "short", "zero", "error"):
                    result, count = simulate(binary, mode)
                    if mode == "full":
                        normal = count
                    if mode in ("zero", "error"):
                        if result != (expected[0], b"", b"") or count != normal:
                            raise AssertionError((binary.name, mode, result, count, normal))
                    elif result != expected:
                        raise AssertionError((binary.name, mode, result, expected))
    print("PASS Windows x64 print and trap writes in dev and release")


if __name__ == "__main__":
    main()
