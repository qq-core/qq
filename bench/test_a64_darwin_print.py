#!/usr/bin/env python3
"""Exercise short and interrupted Darwin print and trap writes in verified ARM64 code."""

import argparse
import os
from pathlib import Path
import struct
import tempfile

from unicorn import UC_HOOK_CODE, arm64_const as arm64

from direct_host import direct_runner, matches_target
from test_a64_darwin_udp import ARGS, ERRNO, MASK, ROOT, STACK, STACK_TOP, STUBS, load_image, require
from test_direct_print_write import EXPECTED, SOURCE
from verify_receipts import build_probe, replay_receipt

EINTR, EPIPE, EAGAIN = 4, 32, 35
TRAP = (b"", b"qq trap 0x04\n")


def emulate(image, expected, fault):
    vm, start, imports = load_image(image)
    stop = STUBS + 16 * len(imports)
    vm.mem_map(STACK, STACK_TOP - STACK)
    vm.mem_map(ERRNO, 0x1000)
    vm.mem_write(ERRNO, struct.pack("<i", fault or 0))
    streams = (bytearray(), bytearray())
    pending = None
    writes = 0
    exited = False

    def write(fd, ptr, size):
        nonlocal pending, writes
        writes += 1
        require(fd in (1, 2) and 0 < size <= 64, f"invalid write({fd}, {ptr}, {size})")
        data = bytes(vm.mem_read(ptr, size))
        if fault == EINTR:
            # Interrupt every suffix once, then accept a single byte.
            if pending is not None:
                require((fd, ptr, data) == pending, f"lost write suffix {pending!r}, got {fd} {data!r}")
            if writes % 2:
                pending = fd, ptr, data
                return -1
            pending = (fd, ptr + 1, data[1:]) if size > 1 else None
            data = data[:1]
        elif fault is not None:
            return -1 if fault else 0
        streams[fd - 1].extend(data)
        return len(data)

    def invoke(emu, addr, _size, _data):
        nonlocal exited
        name = imports[addr]
        sp = emu.reg_read(arm64.UC_ARM64_REG_SP)
        require(sp % 16 == 0, f"unaligned stack at {name!r}")
        a, b, c = (emu.reg_read(reg) for reg in ARGS[:3])
        result = 0
        if name == b"_write":
            result = write(a, b, c)
        elif name == b"___error":
            result = ERRNO
        elif name == b"_snprintf":
            require(b == 32 and emu.mem_read(c, 7) == b"%.15g\n\0", "unexpected print_f format")
            require(emu.mem_read(sp, 8) == struct.pack("<d", 9.25), "missing variadic double")
            emu.mem_write(a, b"9.25\n\0")
            result = 5
        elif name == b"_exit":
            require(a == 1, f"unexpected trap exit {a}")
            exited = True
            emu.emu_stop()
        else:
            require(name == b"_signal", f"unexpected libSystem call {name!r}")
        # A call can overwrite all volatile registers holding the original arguments.
        for i in range(1, 18):
            emu.reg_write(getattr(arm64, f"UC_ARM64_REG_X{i}"), 0xa5a5a5a5a5a5a5a5)
        emu.reg_write(ARGS[0], result & MASK)

    vm.hook_add(UC_HOOK_CODE, invoke, begin=STUBS, end=stop - 1)
    vm.reg_write(arm64.UC_ARM64_REG_LR, stop)
    vm.reg_write(arm64.UC_ARM64_REG_SP, STACK_TOP)
    vm.emu_start(start, stop, timeout=2_000_000, count=100_000)
    require(exited == (expected == TRAP), "unexpected exit path")
    if not exited:
        require(vm.reg_read(arm64.UC_ARM64_REG_PC) == stop, "print fixture did not return")
        require(vm.reg_read(arm64.UC_ARM64_REG_SP) == STACK_TOP, "print fixture did not restore SP")
        require(vm.reg_read(ARGS[0]) == 0, "print fixture failed")
    want = expected if fault in (None, EINTR) else (b"", b"")
    require(streams == want and pending is None, f"write result {streams!r}, remaining {pending!r}")
    return writes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", required=True, type=Path)
    qq = parser.parse_args().qq.resolve()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-darwin-print-") as tmp:
        work = Path(tmp).resolve()
        probe = build_probe(qq, ROOT, work, settings, direct=direct_runner("x86_64-linux", ROOT) == ())
        for name, text, expected in (("output", SOURCE, EXPECTED), ("trap", "main() uses panic: trap()\n", TRAP)):
            source = work / f"{name}.qq"
            source.write_text(text, encoding="utf-8")
            for release in (False, True):
                binary = work / f"{name}-{release}"
                replay_receipt(qq, probe, "aarch64", source, binary, settings, release=release, cwd=ROOT)
                image = binary.read_bytes()
                require(matches_target(image, "aarch64"), "expected a Darwin ARM64 executable")
                count = emulate(image, expected, None)
                emulate(image, expected, EINTR)
                for error in (0, EPIPE, EAGAIN):
                    require(emulate(image, expected, error) == count, f"retried write on result {error}")
    print("PASS Darwin ARM64 print and trap writes in dev and release")


if __name__ == "__main__":
    main()
