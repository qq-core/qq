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


def simulate(binary, expected, plan=None):
    streams = (bytearray(), bytearray())
    calls = []
    pending = None

    def write(uc, _addr, _size, _data):
        nonlocal pending
        fd = uc.reg_read(reg.UC_X86_REG_RCX)
        ptr = uc.reg_read(reg.UC_X86_REG_RDX)
        n = uc.reg_read(reg.UC_X86_REG_R8) & 0xffffffff
        out = uc.reg_read(reg.UC_X86_REG_R9)
        sp = uc.reg_read(reg.UC_X86_REG_RSP)
        if sp % 16 != 8 or uc.mem_read(sp + 40, 8) != bytes(8):
            raise AssertionError("expected an aligned, synchronous WriteFile call")
        i = len(calls)
        if fd not in (1, 2) or not 0 < n <= 64 or i >= len(VALUES):
            raise AssertionError(f"unexpected WriteFile({fd}, {ptr}, {n}) on call {i}")
        data = bytes(uc.mem_read(ptr, n))
        result = n
        if plan is not None:
            if i >= len(plan) or plan[i][:2] != (fd, data):
                raise AssertionError(f"unexpected WriteFile {i} on handle {fd} with {data!r}")
            if pending is not None and ptr != pending:
                raise AssertionError(f"WriteFile {i} expected pointer {pending}, got {ptr}")
            result = plan[i][2]
        calls.append((fd, data))
        pending = ptr + result if 0 < result < n else None
        if result > 0:
            streams[fd - 1].extend(data[:result])
        # On failure the byte count may be stale. Only the low 32 bits of BOOL count.
        uc.mem_write(out, struct.pack("<I", 1 if result < 0 else result))
        # The callee can overwrite its home area and the fifth argument.
        uc.mem_write(sp + 8, b"\xa5" * 40)
        for r in (reg.UC_X86_REG_RCX, reg.UC_X86_REG_RDX, reg.UC_X86_REG_R8,
                  reg.UC_X86_REG_R9, reg.UC_X86_REG_R10, reg.UC_X86_REG_R11):
            uc.reg_write(r, 0xa5a5a5a5a5a5a5a5)
        success = 0x100 if 1 < result < n else int(result >= 0)
        uc.reg_write(reg.UC_X86_REG_RAX, (1 << 32) | success)

    status, stdout, stderr = run_with_stubs(binary, {("kernel32.dll", "WriteFile"): write})
    if stdout or stderr or not calls:
        raise AssertionError(f"missed WriteFile calls in {binary.name}")
    if plan is not None and len(calls) != len(plan):
        raise AssertionError(f"{binary.name} issued {len(calls)} of {len(plan)} writes")
    if pending is not None or (status, *streams) != expected:
        raise AssertionError((binary.name, status, streams, expected, pending))
    return calls


def check_writes(binary, expected):
    calls = simulate(binary, expected)
    width = max(len(data) for _, data in calls)
    if width <= 2:
        raise AssertionError("fixture needs a multi-byte short write")
    for step in range(1, width):
        plan = [(fd, data[i:], min(step, len(data) - i))
                for fd, data in calls for i in range(0, len(data), step)]
        simulate(binary, expected, plan)

    # Stop on zero progress or failure. After a short write only its suffix is lost.
    for result in (0, -1):
        simulate(binary, (expected[0], b"", b""), [(fd, data, result) for fd, data in calls])
        plan = []
        streams = (bytearray(), bytearray())
        stopped = False
        for fd, data in calls:
            if not stopped and len(data) > 2:
                plan.extend(((fd, data, 2), (fd, data[2:], result)))
                data = data[:2]
                stopped = True
            else:
                plan.append((fd, data, len(data)))
            streams[fd - 1].extend(data)
        simulate(binary, (expected[0], *streams), plan)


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
                check_writes(binary, expected)
    print("PASS Windows x64 print and trap writes in dev and release")


if __name__ == "__main__":
    main()
