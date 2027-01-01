#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check the monotonic deadline and lock handoff of Linux condition waits."""
import os
import struct

from direct_host import build_verified, require_output
from direct_linux import TARGETS
from emu_smoke import run_elf_arm64, run_elf_rv64
from linux_syscall import emulate, run
from test_cond_wait_timeout import PROGRAM

# A contended mutex forces a wake syscall at unlock, making the order observable.
CASES = (
    (25, 17, 990_000_000, -110),  # Carry into the next second, then expire.
    (1001, 1 << 32, 999_000_000, -4),  # Exact carry and interruption.
    (0xffff_ffff_ffff_ffff, 160, 432_109_876, -11),  # Generation changed.
    (2003, 9, 456_789, 0),
)
SOURCE = """wait(ms uint,wake bool) bool uses sync mem:
 cv=0xfffffffd as uint
 mu=2 as uint
 woke=cond_wait_timeout((&cv) as uint,(&mu) as uint,ms)
 woke==wake&&atomic_load(&mu)==1&&atomic_load(&cv)==0xfffffffd

main() int uses sync mem:
""" + "".join(f" if !wait({ms},{str(rc != -110).lower()}): return {i}\n"
              for i, (ms, _, _, rc) in enumerate(CASES, 1)) + " 0\n"


# These runners can advance to the deadline when every guest thread is blocked.
EXPIRY = """main() int uses sync mem io:
 cv=0 as uint
 mu=1 as uint
 start=clock_ns()
 if cond_wait_timeout((&cv) as uint,(&mu) as uint,3_600_000): return 1
 if atomic_load(&mu)!=1||clock_ns()-start<3_600_000_000_000: return 2
 0
"""


def trace(image, target, fault=None):
    steps = []
    index = mutex = 0

    def syscall(uc, nr, a0, a1, a2, a3, a4, a5):
        nonlocal index, mutex
        if nr == 134 and not steps and (a0, a2, a3) == (13, 0, 8):  # Ignore SIGPIPE at startup.
            return 0
        if nr == 64 and a0 == 2:
            if mutex and int.from_bytes(uc.mem_read(mutex, 4), "little") != 1:
                raise RuntimeError("trap before reacquiring the mutex")
            steps.append(bytes(uc.mem_read(a1, a2)))
            return a2
        if nr in (93, 94):
            steps.append(("exit", a0))
            uc.emu_stop()
            return 0
        _, sec, ns, status = CASES[index]
        if nr == 113 and a0 == 1:  # CLOCK_MONOTONIC
            steps.append("clock")
            if fault == "clock":
                return -22
            uc.mem_write(a1, struct.pack("<qq", sec, ns))
            return 0
        if nr == 98 and a1 == 129 and a2 == 1:  # FUTEX_WAKE_PRIVATE
            mutex = a0
            if any(uc.mem_read(mutex, 4)):
                raise RuntimeError("wake with locked mutex")
            steps.append("unlock")
            return 0
        if nr == 98 and a1 in (128, 137):
            if not mutex or any(uc.mem_read(mutex, 4)):
                raise RuntimeError("wait with locked mutex")
            if a2 != 0xfffffffd or int.from_bytes(uc.mem_read(a0, 4), "little") != a2:
                raise RuntimeError("wrong condition generation")
            steps.append((a1, struct.unpack("<qq", uc.mem_read(a3, 16)), a5 & 0xffffffff))
            if fault == "wait":
                return -22
            index += 1
            mutex = 0
            return status
        raise RuntimeError(f"unexpected {target} syscall {nr} ({a0}, {a1}, {a2})")

    emulate(image, target, syscall)
    return steps


def check(qq, std, work):
    source = work / "wait.qq"
    source.write_text(SOURCE, encoding="ascii")
    settings = dict(os.environ, QQ_STD=str(std), QQ_NO_CACHE="1")
    expected = []
    for ms, sec, ns, _ in CASES:
        deadline = divmod(sec * 10**9 + ns + ms * 10**6, 10**9)
        expected.extend(["clock", "unlock", (137, deadline, 0xffffffff)])
    expected.append(("exit", 0))
    failures = []
    for target in TARGETS:
        for profile, flags in (("checked", []), ("release", ["--release"])):
            image = work / f"{target}-{profile}"
            build_verified(qq, target, source, image, *flags, env=settings)
            seen = trace(image, target)
            if seen != expected:
                failures.append(f"FAIL {target} {profile}: {seen!r}, expected {expected!r}")
                continue
            for fault, prefix in (("clock", 1), ("wait", 3)):
                error = trace(image, target, fault)
                if error != expected[:prefix] + [b"qq trap 0x12\n", ("exit", 1)]:
                    raise RuntimeError(f"{image.name} {fault} failure: {error!r}")
            print(f"PASS {target} {profile} condition deadlines")
    if failures:
        raise SystemExit("\n".join(failures))

    for name, target, runner, program in (
        ("expiry", "aarch64-linux", run_elf_arm64, EXPIRY),
        ("expiry", "riscv64-linux", run_elf_rv64, EXPIRY),
        ("signal", "riscv64-linux", run_elf_rv64, PROGRAM),
    ):
        image = work / f"{target}-{name}"
        source.write_text(program, encoding="ascii")
        build_verified(qq, target, source, image, "--release", env=settings)
        require_output(image.name, *runner(image))
        print(f"PASS {target} emulated {name}")


if __name__ == "__main__":
    run(check, __doc__)
