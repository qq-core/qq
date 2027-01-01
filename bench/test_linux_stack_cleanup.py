#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check worker stack ownership when Linux thread startup fails."""
import os

from direct_host import build_verified
from direct_linux import TARGETS
from linux_syscall import MASK, emulate, run

SOURCE = """mark(p uint) uses sync mem: _=atomic_add(p as *uint,1)

main() int uses sync mem:
 ran=0 as uint
 if thread_spawn(mark,(&ran) as uint)!=0: return 1
 atomic_load(&ran) as int
"""
GUARD = 64 * 1024
LENGTH = GUARD + 2 * 1024 * 1024
# A nonzero address whose low word is zero catches truncated pointers.
BASE = 0x1_0000_0000


def trace(image, target, mapping, guard):
    from unicorn import UC_PROT_READ, UC_PROT_WRITE

    events = []

    def syscall(uc, nr, a0, a1, a2, a3, a4, a5):
        if nr == 134 and not events and (a0, a2, a3) == (13, 0, 8):  # Ignore SIGPIPE at startup.
            return 0
        if nr == 222:  # mmap
            if (a0, a1, a2, a3, a4, a5) != (0, LENGTH, 3, 0x22, MASK, 0):
                raise RuntimeError("expected a private anonymous worker stack")
            events.append("map")
            if mapping >= 0:
                uc.mem_map(mapping, LENGTH, UC_PROT_READ | UC_PROT_WRITE)
            return mapping
        if nr == 226:  # mprotect
            if (a0, a1, a2) != (BASE, GUARD, 0):
                raise RuntimeError("expected PROT_NONE on the low guard")
            events.append("guard")
            if guard == 0:
                uc.mem_protect(a0, a1, 0)
            return guard
        if nr == 220:  # clone
            if not BASE + GUARD < a1 < BASE + LENGTH or a1 % 16:
                raise RuntimeError(f"invalid child stack {a1:#x}")
            events.append("clone")
            return -11  # EAGAIN
        if nr == 215:  # munmap
            if (a0, a1) != (mapping, LENGTH):
                raise RuntimeError(f"unexpected stack release at {a0:#x} for {a1} bytes")
            events.append("unmap")
            uc.mem_unmap(a0, a1)
            return 0
        if nr in (93, 94):  # exit, exit_group
            events.append(f"exit {a0}")
            uc.emu_stop()
            return 0
        raise RuntimeError(f"unexpected {target} syscall {nr}")

    emulate(image, target, syscall)
    return events


def check(qq, std, work):
    source = work / "spawn.qq"
    source.write_text(SOURCE, encoding="ascii")
    settings = dict(os.environ, QQ_STD=str(std), QQ_NO_CACHE="1")
    failures = []
    for target in TARGETS:
        for profile, flags in (("checked", []), ("release", ["--release"])):
            image = work / f"{target}-{profile}"
            build_verified(qq, target, source, image, *flags, env=settings)
            for case, mapping, guard, steps in (
                ("address-zero", 0, 0, ["unmap"]),
                ("no-memory", -12, 0, []),
                ("error-boundary", -4095, 0, []),
                ("guard-error", BASE, -12, ["guard", "unmap"]),
                ("clone-error", BASE, 0, ["guard", "clone", "unmap"]),
            ):
                label = f"{target} {profile} {case}"
                expected = ["map", *steps, "exit 0"]
                seen = trace(image, target, mapping, guard)
                if seen != expected:
                    failures.append(f"FAIL {label}: {seen!r}, expected {expected!r}")
                else:
                    print(f"PASS {label}")
    if failures:
        raise SystemExit("\n".join(failures))


if __name__ == "__main__":
    run(check, __doc__)
