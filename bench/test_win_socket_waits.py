#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise interrupted Win64 socket calls and stale poll results without a live network."""
import argparse
from collections import Counter
import os
from pathlib import Path
import struct
import tempfile

from unicorn import x86_const as reg

from direct_host import direct_runner
from test_win_sleep import ROOT, run_with_stubs
from verify_receipts import build_probe, replay_receipt


SOURCE = """main() int uses io net mem:
 listener=((1<<62)|19) as int
 fd=tcp_accept(listener)
 if fd!=((1<<62)|23) as int: return 10
 b byte=7
 h=fd as uint
 if write_fd(h,&b,0)!=0||read_fd(h,&b,0)!=0: return 11
 if write_fd(h,&b,1)!=1||read_fd(h,&b,1)!=1||b!=8: return 12
 if read_fd(h,&b,1)!=-11: return 13
 mask=1
 got=0
 if poll_fds(&fd,&mask,&got,1,25)!=1||got!=1: return 14
 if poll_fds(&fd,&mask,&got,1,5)!=0||got!=0: return 15
 if poll_fds(&fd,&mask,&got,1,0)!=0||got!=0: return 16
 if close_fd(h)!=0: return 17
 0
"""


def check(binary):
    calls = Counter()
    errors = iter((10004, 10004, 10004, 10035, 10004, 10004, 10004))
    ticks = iter((50, 59, 100, 106))
    waits = iter((25, 16, 5, 0))

    def reply(uc, name, a, b, c, d):
        calls[name] += 1
        if name == "WSAStartup":
            uc.mem_write(b, struct.pack("<H", a))
        elif name == "WSAGetLastError":
            return next(errors)
        elif name == "GetTickCount64":
            return next(ticks)
        elif name == "accept":
            if (a, b, c) != (19, 0, 0):
                raise AssertionError("accept must retry the listener")
            return -1 if calls[name] == 1 else 23
        elif name == "SetHandleInformation":
            if (a, b, c) != (23, 1, 0):
                raise AssertionError("unexpected child handle flags")
            return 1
        elif name in ("send", "recv"):
            if (a, c, d) != (23, 1, 0) or uc.mem_read(b, 1) != bytes([7 if calls[name] <= 2 else 8]):
                raise AssertionError(f"{name} arguments changed across interruption")
            if calls[name] != 2:
                return -1
            if name == "recv":
                uc.mem_write(b, bytes([8]))
            return 1
        elif name == "WSAPoll":
            fd, mask = struct.unpack("<QH", uc.mem_read(a, 10))
            if (fd, mask, b, c) != (23, 256, 1, next(waits)):
                raise AssertionError("poll did not preserve the socket and remaining timeout")
            # An interrupted call may leave revents populated.
            uc.mem_write(a + 10, struct.pack("<H", 256))
            return 1 if calls[name] == 2 else -1
        return 0

    def stub(name):
        def call(uc, _addr, _size, _data):
            sp = uc.reg_read(reg.UC_X86_REG_RSP)
            if sp % 16 != 8:
                raise AssertionError(f"stack alignment at {name}")
            args = (reg.UC_X86_REG_RCX, reg.UC_X86_REG_RDX, reg.UC_X86_REG_R8, reg.UC_X86_REG_R9)
            result = reply(uc, name, *(uc.reg_read(r) for r in args))
            uc.mem_write(sp + 8, bytes(32))
            for r in (*args, reg.UC_X86_REG_R10, reg.UC_X86_REG_R11):
                uc.reg_write(r, 0)
            uc.reg_write(reg.UC_X86_REG_RAX, result)
        return call

    winsock = ("WSAStartup", "WSACleanup", "WSAGetLastError", "WSAPoll", "ioctlsocket",
               "accept", "send", "recv", "setsockopt", "closesocket")
    stubs = {("ws2_32.dll", name): stub(name) for name in winsock}
    for name in ("SetHandleInformation", "GetTickCount64"):
        stubs["kernel32.dll", name] = stub(name)
    result = run_with_stubs(binary, stubs)
    if result != (0, b"", b"") or any(list(plan) for plan in (ticks, errors, waits)):
        raise AssertionError(f"unexpected socket call sequence, exit {result[0]}, calls {calls}")
    if calls["SetHandleInformation"] != 1 or calls["closesocket"] != 1:
        raise AssertionError("accepted socket lifetime")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", required=True, type=Path)
    qq = parser.parse_args().qq.resolve()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-win-waits-") as tmp:
        work = Path(tmp).resolve()
        probe = build_probe(qq, ROOT, work, settings, direct=direct_runner("x86_64-linux", ROOT) == ())
        source = work / "waits.qq"
        source.write_text(SOURCE, encoding="utf-8")
        for release in (False, True):
            binary = work / f"waits-{release}.exe"
            replay_receipt(qq, probe, "x86_64-windows", source, binary, settings, release=release, cwd=ROOT)
            check(binary)
    print("PASS Win64 socket interruptions and poll deadlines")


if __name__ == "__main__":
    main()
