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


def emulate(image, expected, *, trap, plan=None):
    vm, start, imports = load_image(image)
    stop = STUBS + 16 * len(imports)
    vm.mem_map(STACK, STACK_TOP - STACK)
    vm.mem_map(ERRNO, 0x1000)
    streams = (bytearray(), bytearray())
    calls = []
    pending = None
    exited = False

    def write(fd, ptr, size):
        nonlocal pending
        require(fd in (1, 2) and 0 < size <= 64, f"invalid write({fd}, {ptr}, {size})")
        data = bytes(vm.mem_read(ptr, size))
        result = size
        if plan is not None:
            index = len(calls)
            require(index < len(plan), f"extra write {fd} {data!r}")
            want_fd, want_data, result = plan[index]
            require((fd, data) == (want_fd, want_data), f"write {index}: expected {plan[index]}, got {fd} {data!r}")
            require(pending is None or ptr == pending, f"write {index}: expected pointer {pending}, got {ptr}")
        calls.append((fd, data))
        if result < 0:
            vm.mem_write(ERRNO, struct.pack("<i", -result))
            pending = ptr if result == -EINTR else None
            return -1
        pending = ptr + result if 0 < result < size else None
        streams[fd - 1].extend(data[:result])
        return result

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
    require(exited == trap, "unexpected exit path")
    if not exited:
        require(vm.reg_read(arm64.UC_ARM64_REG_PC) == stop, "print fixture did not return")
        require(vm.reg_read(arm64.UC_ARM64_REG_SP) == STACK_TOP, "print fixture did not restore SP")
        require(vm.reg_read(ARGS[0]) == 0, "print fixture failed")
    if plan is not None:
        require(len(calls) == len(plan), f"only {len(calls)} of {len(plan)} writes")
    require(streams == expected and pending is None, f"write result {streams!r}, remaining {pending!r}")
    return calls


def check_writes(image, expected):
    trap = expected == TRAP
    calls = emulate(image, expected, trap=trap)
    # Follow the ordinary call boundaries. Repeat the interruption for larger steps.
    width = max(len(data) for _, data in calls)
    require(width > 2, "fixture needs a multi-byte short write")
    for step in range(1, width):
        plan = []
        for fd, data in calls:
            for offset in range(0, len(data), step):
                suffix = data[offset:]
                plan.extend([(fd, suffix, -EINTR)] * min(step, 2))
                plan.append((fd, suffix, min(step, len(suffix))))
        emulate(image, expected, trap=trap, plan=plan)

    # A terminal result discards only the current suffix. Later calls must still run in order.
    for result in (0, -EPIPE, -EAGAIN):
        plan = [(fd, data, result) for fd, data in calls]
        emulate(image, (b"", b""), trap=trap, plan=plan)
        accepted = (bytearray(), bytearray())
        plan = []
        for fd, data in calls:
            n = min(2, len(data) - 1)
            if n:
                plan.append((fd, data, n))
                accepted[fd - 1].extend(data[:n])
            plan.extend(((fd, data[n:], -EINTR), (fd, data[n:], result)))
        emulate(image, accepted, trap=trap, plan=plan)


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
                check_writes(image, expected)
    print("PASS Darwin ARM64 print and trap writes in dev and release")


if __name__ == "__main__":
    main()
