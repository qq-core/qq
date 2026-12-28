#!/usr/bin/env python3
"""Check Darwin UDP socket arguments and packet results in verified ARM64 code."""

import argparse
from collections import deque
from ipaddress import IPv6Address
import os
from pathlib import Path
import struct
import subprocess
import tempfile

from unicorn import UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM, Uc
from unicorn import arm64_const as arm64

from direct_host import verified_artifact
from test_a64_darwin_extern_abi import read_macho

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tests" / "qq" / "net_udp_darwin_abi.qq"
FD = 17
MSG_DONTWAIT = 0x80
MSG_TRUNC = 0x10
IPV4 = struct.pack("<BB2s4s8x", 16, 2, b"\xbe\xef", b"\x7f\0\0\1")
IPV6 = struct.pack("<BB2sI16sI", 28, 30, b"\xbe\xef", 0, IPv6Address("fe80::9").packed, 17)
STUBS, STACK, ERRNO = 0x30000000, 0x40000000, 0x50000000
STACK_TOP = STACK + 0x10000
ARGS = tuple(getattr(arm64, f"UC_ARM64_REG_X{i}") for i in range(6))
MASK = (1 << 64) - 1
RET = bytes.fromhex("c0035fd6")


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def load_image(image):
    segments, sections, entry, imports = read_macho(image)
    vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    for name, (addr, size, data) in segments.items():
        if name != b"__PAGEZERO" and size:
            vm.mem_map(addr, size)
            if data:
                vm.mem_write(addr, data)
    require(entry is not None, "expected a Mach-O executable entry")
    start = segments[b"__TEXT"][0] + entry
    got, data, _ = sections[b"__got"]
    require(len(data) == 8 * len(imports), "unexpected Darwin import table")
    require(16 * (len(imports) + 1) <= 0x1000, "Darwin import table does not fit test stubs")
    vm.mem_map(STUBS, 0x1000)
    calls = {}
    for slot, name in enumerate(imports):
        dest = STUBS + 16 * slot
        vm.mem_write(dest, RET)
        vm.mem_write(got + 8 * slot, struct.pack("<Q", dest))
        calls[dest] = name
    return vm, start, calls


def emulate(image):
    vm, start, imports = load_image(image)
    stop = STUBS + 16 * len(imports)
    vm.mem_map(STACK, 0x10000)
    vm.mem_map(ERRNO, 0x1000)
    vm.mem_write(ERRNO, struct.pack("<i", 4))  # Darwin EINTR

    def signal(args):
        require(args[0] == 13 and vm.mem_read(args[1], 4) == RET, "expected a return-only SIGPIPE handler")
        return 0  # SIG_DFL

    def socket(args):
        require(args[:3] == (2, 2, 0), "expected an IPv4 datagram socket")
        return FD

    def fcntl(command, value):
        def invoke(args):
            sp = vm.reg_read(arm64.UC_ARM64_REG_SP)
            require(args[:2] == (FD, command), "fcntl received the wrong descriptor or command")
            require(struct.unpack("<Q", vm.mem_read(sp, 8))[0] == value, "fcntl variadic argument missing from stack")
            return 0

        return invoke

    def bind(args):
        fd, addr, size = args[:3]
        require(fd == FD and size == len(IPV4), "bind received an invalid IPv4 socket address length")
        require(vm.mem_read(addr, size) == IPV4, "Darwin bind address byte order differs")
        return 0

    def send(result):
        def invoke(args):
            fd, data, size, flags, addr, addr_len = args
            require((fd, size, flags, addr, addr_len) == (FD, 2, MSG_DONTWAIT, 0, 0), "unexpected sendto arguments")
            require(vm.mem_read(data, size) == b"ab", "sendto payload differs")
            return result

        return invoke

    def receive(capacity, result, *, peer=b"", payload=b"", flags=0):
        def invoke(args):
            fd, msg, options = args[:3]
            require((fd, options) == (FD, MSG_DONTWAIT), "unexpected recvmsg descriptor or flags")
            name, namelen, iov, iovlen, ctrl, ctrllen, incoming = struct.unpack("<QI4xQI4xQII", vm.mem_read(msg, 48))
            require((namelen, iovlen, ctrl, ctrllen, incoming) == (28, 1, 0, 0, 0), "unexpected Darwin msghdr layout")
            data, size = struct.unpack("<QQ", vm.mem_read(iov, 16))
            require(size == capacity, "unexpected recvmsg iovec length")
            if result >= 0:
                require(len(payload) == result <= capacity, "invalid test payload")
                vm.mem_write(name, peer)
                vm.mem_write(msg + 8, struct.pack("<I", len(peer)))
                vm.mem_write(msg + 44, struct.pack("<I", flags))
                if payload:
                    vm.mem_write(data, payload)
            return result

        return invoke

    calls = deque((
        (b"_socket", socket),
        (b"_fcntl", fcntl(2, 1)),
        (b"_fcntl", fcntl(4, 4)),
        (b"_bind", bind),
        (b"_sendto", send(-1)),
        (b"___error", lambda _: ERRNO),
        (b"_sendto", send(2)),
        (b"_recvmsg", receive(2, -1)),
        (b"___error", lambda _: ERRNO),
        (b"_recvmsg", receive(2, 2, peer=IPV4, payload=b"ab", flags=MSG_TRUNC)),
        (b"_recvmsg", receive(2, 2, peer=IPV6, payload=b"cd")),
        (b"_recvmsg", receive(1, 0, peer=IPV4)),
        (b"_recvmsg", receive(1, 1, peer=IPV6, payload=b"x")),
    ))
    # Development builds can print trap diagnostics and install a handler before main.
    if b"_signal" in imports.values():
        calls.appendleft((b"_signal", signal))

    def invoke(emu, addr, _size, _data):
        name = imports[addr]
        require(calls and name == calls[0][0], f"unexpected libSystem call {name!r}")
        require(emu.reg_read(arm64.UC_ARM64_REG_SP) % 16 == 0, "libSystem call requires an aligned stack")
        _, callback = calls.popleft()
        result = callback(tuple(emu.reg_read(reg) for reg in ARGS))
        for reg in ARGS[1:]:
            emu.reg_write(reg, 0xa5a5a5a5a5a5a5a5)
        emu.reg_write(ARGS[0], result & MASK)

    vm.hook_add(UC_HOOK_CODE, invoke, begin=STUBS, end=stop - 1)
    vm.reg_write(arm64.UC_ARM64_REG_LR, stop)
    vm.reg_write(arm64.UC_ARM64_REG_SP, STACK_TOP)
    vm.emu_start(start, stop, timeout=2_000_000, count=100_000)
    require(vm.reg_read(arm64.UC_ARM64_REG_PC) == stop, "Darwin UDP fixture did not return")
    status = vm.reg_read(ARGS[0])
    require(status == 0, f"Darwin UDP fixture exited {status}")
    require(not calls, f"{len(calls)} Darwin calls did not run")
    require(vm.reg_read(arm64.UC_ARM64_REG_SP) == STACK_TOP, "Darwin UDP fixture did not restore the stack")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-darwin-udp-") as tmp:
        for flags in ((), ("--release",)):
            binary = Path(tmp) / ("release" if flags else "dev")
            build = subprocess.run(
                [args.qq.resolve(), "build", *flags, "-t", "aarch64", "--verify-output",
                 "--receipt", "-", "-o", binary, SOURCE],
                cwd=ROOT, env=dict(os.environ, QQ_NO_CACHE="1"), stdout=subprocess.PIPE, check=True, timeout=60,
            )
            verified_artifact(build.stdout, binary, "aarch64", bool(flags))
            emulate(binary.read_bytes())
    print("PASS verified Darwin UDP socket ABI and datagram boundaries")


if __name__ == "__main__":
    main()
