#!/usr/bin/env python3
"""Check Darwin ARM64 blocking and timed TCP completion on the original socket."""
import argparse
from pathlib import Path
import struct
import subprocess
import tempfile

from unicorn import UC_HOOK_CODE
from unicorn import arm64_const as arm64

from direct_host import verified_artifact
from test_a64_darwin_udp import ARGS, ERRNO, FD, IPV4, STACK, STACK_TOP, STUBS, load_image, require

CI_SUITE = "sh"

ROOT = Path(__file__).resolve().parents[1]
MAIN = """main() int uses io net:
 fd=tcp_connect("127.0.0.1",48879%s)
 if fd<0: return 0
 close_fd(fd)
 fd
"""
# Return an ordinary C int in W0 with unrelated bits above it.
UPPER = 0x5A5A5A5A << 32
LOW = 0xFFFFFFFF


def emulate(image, mode, case):
    vm, start, imports = load_image(image)
    stop = STUBS + 16 * len(imports)
    vm.mem_map(STACK, STACK_TOP - STACK)
    vm.mem_map(ERRNO, 0x1000)
    string = ERRNO + 64
    events = []
    waits = []
    samples = []
    timed = mode == "timed"
    completed = case in ("immediate", "interrupted", "pending")

    def error(code):
        vm.mem_write(ERRNO, struct.pack("<i", code))
        return -1

    def call(name, args, sp):
        fd, arg, opt, buf, size, _ = args
        if name == b"_signal":
            return 0
        if name == b"_malloc":
            require(fd == 10, "unexpected host allocation")
            return string
        if name == b"_memcpy":
            vm.mem_write(fd, bytes(vm.mem_read(arg, opt)))
            return fd
        if name == b"_inet_pton":
            require(fd == 2 and vm.mem_read(arg, 10) == b"127.0.0.1\0", "wrong host")
            vm.mem_write(opt, IPV4[4:8])
            return 1
        if name == b"_free":
            require(fd == string, "unexpected allocation")
            return 0
        if name == b"_socket":
            require(args[:3] == (2, 1, 0), "wrong TCP socket")
            events.append("socket")
            return FD
        if name == b"___error":
            return ERRNO
        if name == b"_clock_gettime":
            require(timed and fd == 8, "unexpected clock call")
            vm.mem_write(arg, struct.pack("<qq", 1, len(samples) * 10_000_000))
            samples.append(fd)
            return 0
        if name == b"_poll":
            require(arg == 1 and vm.mem_read(fd, 8) == struct.pack("<ihh", FD, 4, 0), "wrong pollfd")
            waits.append(opt & LOW)
            events.append("poll")
            if len(waits) == 1:
                return error(4)
            if case == "pending" and len(waits) == 2:
                return 0
            if case == "poll failure":
                return error(9)
            vm.mem_write(fd + 6, struct.pack("<h", 16 if case == "hangup" else 4))
            return 1
        require(fd == FD, f"{name} used descriptor {fd}")
        if name == b"_fcntl":
            require(arg == 2, "unexpected socket flag change")
            return 0
        if name == b"_setsockopt":
            return 0
        if name == b"_ioctl":
            at = struct.unpack("<Q", vm.mem_read(sp, 8))[0]
            require(arg == 0x8004667E, "unexpected ioctl")
            events.append(f"mode {int.from_bytes(vm.mem_read(at, 4), 'little')}")
            return 0
        if name == b"_connect":
            require(opt == 16 and vm.mem_read(arg, 16) == IPV4, "wrong address or port")
            events.append("connect")
            if case == "immediate":
                return 0
            return error({"pending": 36, "refused": 61}.get(case, 4))
        if name == b"_getsockopt":
            require((arg, opt) == (0xFFFF, 0x1007), "expected SO_ERROR")
            require(vm.mem_read(size, 4) == struct.pack("<I", 4), "wrong socklen")
            events.append("probe")
            if case == "probe failure":
                return error(9)
            vm.mem_write(buf, struct.pack("<i", 61 if case == "socket error" else 0))
            if case == "short":
                vm.mem_write(size, struct.pack("<I", 2))
            return 0
        if name == b"_close":
            events.append("close")
            return 0
        raise AssertionError(f"unexpected import {name}")

    def invoke(cpu, pc, _size, _data):
        name = imports[pc]
        sp = cpu.reg_read(arm64.UC_ARM64_REG_SP)
        require(sp % 16 == 0, "unaligned Darwin call")
        result = call(name, tuple(cpu.reg_read(reg) for reg in ARGS), sp)
        if name not in (b"_malloc", b"_memcpy", b"___error", b"_signal"):
            result = UPPER | (result & LOW)
        for reg in ARGS[1:]:
            cpu.reg_write(reg, UPPER)
        cpu.reg_write(ARGS[0], result)

    vm.hook_add(UC_HOOK_CODE, invoke, begin=STUBS, end=stop - 1)
    vm.reg_write(arm64.UC_ARM64_REG_LR, stop)
    vm.reg_write(arm64.UC_ARM64_REG_SP, STACK_TOP)
    vm.emu_start(start, stop, timeout=2_000_000, count=100_000)
    require(vm.reg_read(arm64.UC_ARM64_REG_PC) == stop, "connect did not return")
    require(vm.reg_read(arm64.UC_ARM64_REG_SP) == STACK_TOP, "stack not restored")
    expected = ["socket", *(["mode 1"] if timed else []), "connect"]
    polls = 0 if case in ("immediate", "refused") else 3 if case == "pending" else 2
    expected.extend(["poll"] * polls)
    if polls and case not in ("poll failure", "hangup"):
        expected.append("probe")
    if timed and completed:
        expected.append("mode 0")
    expected.append("close")
    require(events == expected, f"{mode} {case}: {events!r}, expected {expected!r}")
    require(waits == ([90, 80, 70][:polls] if timed else [LOW] * polls), f"wrong waits {waits}")
    require(vm.reg_read(ARGS[0]) == (FD if completed else 0), f"wrong result for {case}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-darwin-connect-") as tmp:
        path = Path(tmp) / "client.qq"
        binary = path.with_suffix("")
        for mode, suffix in (("blocking", ""), ("zero", ",false,0"), ("timed", ",false,100")):
            path.write_text(MAIN % suffix, encoding="ascii")
            for flags in ((), ("--release",)):
                build = subprocess.run(
                    [args.qq.resolve(), "build", *flags, "-t", "aarch64", "--verify-output",
                     "--receipt", "-", "-o", binary, path], cwd=ROOT, check=True, stdout=subprocess.PIPE, timeout=60)
                verified_artifact(build.stdout, binary, "aarch64", bool(flags))
                image = binary.read_bytes()
                for case in ("interrupted", "immediate", "refused", "hangup", "short",
                             "socket error", "probe failure", "poll failure"):
                    emulate(image, mode, case)
                if mode == "timed":
                    emulate(image, mode, "pending")
    print("PASS Darwin ARM64 socket completion and timed retries")


if __name__ == "__main__":
    main()
