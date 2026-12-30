#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check RV64 poll and timed connect retries with a synthetic monotonic clock."""
import argparse
import os
from pathlib import Path
import struct
import subprocess
import tempfile

import emu_smoke as emu

ROOT = Path(__file__).resolve().parents[1]
MS = 1_000_000
SECOND = 1000 * MS
SIGN_BIT = 1 << 63
MASK = (1 << 64) - 1
POLL = """main() int uses io net mem:
 fds int[1]=[-1]
 events uint[1]=[0]
 ready uint[1]=[0]
 for timeout in [1000,-1,0]:
  if poll_fds(fds.ptr,events.ptr,ready.ptr,1,timeout)!=0: return 1
 0
"""
CONNECT = """main() int uses io net:
 if tcp_connect("127.0.0.1",4040,false,1000)>=0: return 1
 0
"""


def trace(image, start, case, samples):
    from unicorn import riscv_const as reg

    cpu = emu.Uc(emu.UC_ARCH_RISCV, emu.UC_MODE_RISCV64)
    entry, sp, _ = emu._map_linux64(cpu, image, "EM_RISCV", [b"retry"], ())
    cpu.reg_write(reg.UC_RISCV_REG_SP, sp)
    reads, waits, sockets, status = [], [], [], []
    connect = case != "poll"

    def syscall(uc, interrupt, _data):
        if interrupt != 8:  # ECALL from U-mode
            raise RuntimeError(f"unexpected RV64 interrupt {interrupt}")
        nr = uc.reg_read(reg.UC_RISCV_REG_A7)
        a0 = uc.reg_read(reg.UC_RISCV_REG_A0)
        a1 = uc.reg_read(reg.UC_RISCV_REG_A1)
        a2 = uc.reg_read(reg.UC_RISCV_REG_A2)
        if nr in (132, 134):  # sigaltstack, rt_sigaction
            result = 0
        elif nr == 113:  # clock_gettime
            if a0 != 1 or len(reads) >= len(samples):
                raise RuntimeError(f"unexpected monotonic clock request after {reads}")
            value = start + samples[len(reads)] * MS
            reads.append(value)
            uc.mem_write(a1, struct.pack("<qq", *divmod(value, SECOND)))
            result = 0
        elif nr == 73:  # ppoll
            expected = (16, 4, 0) if connect else (-1, 0, 0)
            pollfd = struct.unpack("<ihh", uc.mem_read(a0, 8))
            if a1 != 1 or pollfd != expected:
                raise RuntimeError(f"unexpected pollfd count or contents: {a1}, {pollfd}")
            remaining = None
            if a2:
                sec, ns = struct.unpack("<qq", uc.mem_read(a2, 16))
                remaining = sec * SECOND + ns
            waits.append(remaining)
            # Model the kernel writing back a shorter relative timespec on EINTR.
            if len(waits) == 1 and remaining is not None:
                uc.mem_write(a2, struct.pack("<qq", *divmod(remaining - 20 * MS, SECOND)))
            if case == "connect-ready" and len(waits) == 3:
                uc.mem_write(a0 + 6, struct.pack("<h", 4))
                result = 1
            else:
                result = -4 if len(waits) == 1 or (not connect and len(waits) in (3, 5)) else 0
        elif nr == 198 and connect:  # socket
            if a0 != 2 or a1 & 0x80F != 0x801 or a2 != 0:
                raise RuntimeError("expected a nonblocking IPv4 stream socket")
            sockets.append("socket")
            result = 16
        elif nr == 203 and connect:  # connect
            address = bytes.fromhex("0200 0fc8 7f000001")
            if (a0, a2) != (16, 16) or uc.mem_read(a1, len(address)) != address:
                raise RuntimeError("unexpected loopback address or socket")
            sockets.append("connect")
            result = -115  # EINPROGRESS
        elif nr == 209 and case == "connect-ready":  # getsockopt
            if (a0, a1, a2) != (16, 1, 4):
                raise RuntimeError("expected SOL_SOCKET, SO_ERROR on the original socket")
            slot = uc.reg_read(reg.UC_RISCV_REG_A3)
            length = uc.reg_read(reg.UC_RISCV_REG_A4)
            if uc.mem_read(length, 4) != struct.pack("<I", 4):
                raise RuntimeError("unexpected SO_ERROR result size")
            uc.mem_write(slot, struct.pack("<i", 111))
            sockets.append("so_error")
            result = 0
        elif nr == 57 and connect:  # close
            if a0 != 16:
                raise RuntimeError(f"unexpected close({a0})")
            sockets.append("close")
            result = 0
        elif nr in (93, 94):  # exit, exit_group
            status.append(a0)
            uc.emu_stop()
            return
        else:
            raise RuntimeError(f"unexpected RV64 syscall {nr}")
        uc.reg_write(reg.UC_RISCV_REG_A0, result & MASK)

    cpu.hook_add(emu.UC_HOOK_INTR, syscall)
    cpu.emu_start(entry, 0, count=100_000)
    return reads, waits, sockets, status


def check(qq, std, work):
    settings = dict(os.environ, QQ_STD=str(std), QQ_NO_CACHE="1")
    socket = ["socket", "connect"]
    cases = (("poll", POLL, [0, 200], [1000, 800, None, None, 0], []),
             ("connect-expiry", CONNECT, [0, 50, 200, 350, 1000], [950, 800, 650], [*socket, "close"]),
             ("connect-ready", CONNECT, [0, 50, 200, 350], [950, 800, 650], [*socket, "so_error", "close"]))
    failures = []
    for case, source, samples, waits, sockets in cases:
        path = work / f"{case}.qq"
        path.write_text(source, encoding="ascii")
        for profile, flags in (("checked", []), ("release", ["--release"])):
            image = work / f"{case}-{profile}"
            subprocess.run([qq, "build", "--verify-output", "-t", "riscv64-linux", *flags, "-o", image, path],
                           env=settings, check=True, timeout=60)
            starts = [("ordinary", SECOND), ("zero start", 0),
                      ("signed boundary", SIGN_BIT - 500 * MS), ("retry across bit 63", SIGN_BIT - 100 * MS),
                      ("last second", MASK - SECOND)]
            if samples[-1] < 1000:
                # Adding the duration would give zero, also the blocking-connect sentinel.
                starts.append(("wrapped deadline", MASK + 1 - SECOND))
            for label, start in starts:
                durations = [value * MS if value is not None else None for value in waits]
                expected = ([start + sample * MS for sample in samples], durations, sockets, [0])
                seen = trace(image, start, case, samples)
                if seen != expected:
                    failures.append(f"FAIL {case} {profile} {label}: {seen!r}, expected {expected!r}")
                else:
                    print(f"PASS {case} {profile} {label}")
    if failures:
        raise SystemExit("\n".join(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    if not emu.HAS_UNICORN:
        parser.error("the Unicorn Python package is required to run the RV64 fixtures")
    with tempfile.TemporaryDirectory(prefix="qq-rv64-poll-retry-") as tmp:
        check(args.qq.resolve(), args.std.resolve(), Path(tmp))
