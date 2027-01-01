#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check direct Linux poll and timed connect retries with a synthetic monotonic clock."""
import os
import struct

from direct_host import build_verified
from direct_linux import TARGETS
from linux_syscall import MASK, emulate, run

MS = 1_000_000
SECOND = 1000 * MS
SIGN_BIT = 1 << 63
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


def trace(image, target, start, case, samples, replies):
    reads, waits, sockets, status = [], [], [], []
    connect = case != "poll"

    def syscall(uc, nr, a0, a1, a2, a3, a4, _a5):
        if nr in (132, 134):  # sigaltstack, rt_sigaction
            return 0
        if nr == 113:  # clock_gettime
            if a0 != 1 or len(reads) >= len(samples):
                raise RuntimeError(f"unexpected monotonic clock request after {reads}")
            value = start + samples[len(reads)]
            reads.append(value)
            uc.mem_write(a1, struct.pack("<qq", *divmod(value, SECOND)))
            return 0
        if nr == 73:  # poll on x64, ppoll on Arm64 and RV64
            if connect and (sockets != ["socket", "connect"] or len(reads) != len(waits) + 2):
                raise RuntimeError("expected a fresh clock sample before each connect wait")
            expected = (16, 4, 0) if connect else (-1, 0, 0)
            pollfd = struct.unpack("<ihh", uc.mem_read(a0, 8))
            if a1 != 1 or pollfd != expected:
                raise RuntimeError(f"unexpected pollfd count or contents: {a1}, {pollfd}")
            if len(waits) >= len(replies):
                raise RuntimeError(f"extra wait after {waits}")
            result = replies[len(waits)]
            remaining = None
            if target == "x86_64-linux":
                ms = a2 & 0xFFFFFFFF
                if ms < 1 << 31:
                    remaining = ms * MS
            elif a3:
                raise RuntimeError("unexpected ppoll signal mask")
            elif a2:
                sec, ns = struct.unpack("<qq", uc.mem_read(a2, 16))
                if sec < 0 or not 0 <= ns < SECOND:
                    raise RuntimeError(f"invalid ppoll timespec: {sec}, {ns}")
                remaining = sec * SECOND + ns
                # The kernel may shorten the relative timespec on EINTR.
                if result == -4:
                    left = max(0, remaining - 20 * MS)
                    uc.mem_write(a2, struct.pack("<qq", *divmod(left, SECOND)))
            waits.append(remaining)
            if result == 1:
                uc.mem_write(a0 + 6, struct.pack("<h", 4))
            return result
        if nr in (198, 203) and connect and len(reads) != 1:
            raise RuntimeError("socket setup must count against the connect timeout")
        if nr == 198 and connect:  # socket
            if a0 != 2 or a1 & 0x80F != 0x801 or a2 != 0:
                raise RuntimeError("expected a nonblocking IPv4 stream socket")
            sockets.append("socket")
            return 16
        if nr == 203 and connect:  # connect
            address = bytes.fromhex("0200 0fc8 7f000001")
            if (a0, a2) != (16, 16) or uc.mem_read(a1, len(address)) != address:
                raise RuntimeError("unexpected loopback address or socket")
            sockets.append("connect")
            return -4 if case == "connect-retry" else -115  # EINTR or EINPROGRESS
        if nr == 209 and case == "connect-ready":  # getsockopt
            if len(waits) != len(replies):
                raise RuntimeError("SO_ERROR before readiness")
            if (a0, a1, a2) != (16, 1, 4):
                raise RuntimeError("expected SOL_SOCKET, SO_ERROR on the original socket")
            if uc.mem_read(a4, 4) != struct.pack("<I", 4):
                raise RuntimeError("unexpected SO_ERROR result size")
            uc.mem_write(a3, struct.pack("<i", 111))
            sockets.append("so_error")
            return 0
        if nr == 57 and connect:  # close
            if a0 != 16:
                raise RuntimeError(f"unexpected close({a0})")
            sockets.append("close")
            return 0
        if nr in (93, 94):  # exit, exit_group
            status.append(a0)
            uc.emu_stop()
            return 0
        raise RuntimeError(f"unexpected {target} syscall {nr}")

    emulate(image, target, syscall)
    return reads, waits, sockets, status


def scenarios(target):
    # Each reply is a syscall result. A zero can precede the deadline.
    yield "poll", [0, 200 * MS], [-4, 0, -4, 0, -4], [SECOND, 800 * MS, None, None, 0], []
    socket = ["socket", "connect"]
    samples = [0, 50 * MS, 200 * MS, 350 * MS]
    waits = [950 * MS, 800 * MS, 650 * MS]
    yield "connect-expiry", [*samples, SECOND], [-4, 0, 0], waits, [*socket, "close"]
    yield "connect-ready", samples, [-4, 0, 1], waits, [*socket, "so_error", "close"]
    yield "connect-elapsed", [0, SECOND], [], [], [*socket, "close"]
    # Interrupt connect itself and two waits. Only poll rounds the last nanosecond up to a millisecond.
    remaining = [999 * MS, 80 * MS, MS] if target == "x86_64-linux" else [999 * MS - 3, 80 * MS - 31, 1]
    yield "connect-retry", [0, MS + 3, 920 * MS + 31, SECOND - 1, SECOND], [-4, -4, 0], remaining, [*socket, "close"]


def check(qq, std, work):
    settings = dict(os.environ, QQ_STD=str(std), QQ_NO_CACHE="1")
    failures = []
    sources = {"poll": POLL, "connect": CONNECT}
    for name, source in sources.items():
        (work / f"{name}.qq").write_text(source, encoding="ascii")
    for target in TARGETS:
        for profile, flags in (("checked", []), ("release", ["--release"])):
            images = {}
            for name in sources:
                image = work / f"{name}-{target}-{profile}"
                build_verified(qq, target, work / f"{name}.qq", image, *flags, env=settings)
                images[name] = image
            for case, samples, replies, waits, sockets in scenarios(target):
                image = images["poll" if case == "poll" else "connect"]
                starts = [("ordinary", SECOND), ("zero start", 0),
                          ("signed boundary", SIGN_BIT - 500 * MS), ("retry across bit 63", SIGN_BIT - 100 * MS),
                          ("last second", MASK - SECOND)]
                if samples[-1] < SECOND:
                    # Adding the duration would give zero, also the blocking-connect sentinel.
                    starts.append(("wrapped deadline", MASK + 1 - SECOND))
                for label, start in starts:
                    expected = ([start + sample for sample in samples], waits, sockets, [0])
                    seen = trace(image, target, start, case, samples, replies)
                    if seen != expected:
                        failures.append(f"FAIL {target} {case} {profile} {label}: {seen!r}, expected {expected!r}")
                    else:
                        print(f"PASS {target} {case} {profile} {label}")
    if failures:
        raise SystemExit("\n".join(failures))


if __name__ == "__main__":
    run(check, __doc__)
