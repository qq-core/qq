#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check Linux path arguments and status codes without providing a heap."""
import os

from direct_host import build_verified
from linux_syscall import MASK, emulate, run

CI_SUITE = "sh"
PATH = "qABC" + "x" * 4090 + "z"
CALLS = (("file_exists", 48, 0), ("mkdir", 34, 0o700), ("remove_file", 35, 0), ("sys_rmdir", 35, 0x200))


def program(op):
    success, failure = ("true", "false") if op == "file_exists" else ("0", "-1")
    return f"""main() int uses io:
 name="{PATH}y"
 if {op}(name[1..4])!={success}: return 1
 if {op}(name[1..17])!={failure}: return 2
 if {op}("123456789abcdef\\x00")!={failure}: return 3
 if {op}("123456789abcdef0\\x00b")!={failure}: return 4
 if {op}("")!={failure}: return 5
 if {op}(name[..4095])!={success}: return 6
 if {op}(name)!={failure}: return 7
 if {op}(name[..4])!={success}: return 8
 if {op}("\\xff\\xff\\xff\\xff")!={success}: return 9
 if {op}("\\x00abc")!={failure}: return 10
 if {op}("a\\x00bc")!={failure}: return 11
 if {op}("ab\\x00c")!={failure}: return 12
 0
"""


def check_image(image, target, number, mode):
    # Only x86-64 uses access(path, mode) instead of faccessat(dirfd, path, mode).
    access = target == "x86_64-linux" and number == 48
    expected = [(b"ABC", 0), (PATH[1:17].encode("ascii"), -13), (b"", -2), (b"", -2), (b"", -2),
                (PATH.encode("ascii"), 0), (b"qABC", 0), (b"\xff" * 4, 0), (b"", -2), (b"", -2), (b"", -2)]
    seen = 0
    status = None

    def syscall(uc, nr, fd, path, arg, *_):
        nonlocal seen, status
        if nr == 134 and fd == 13:
            return 0
        if nr in (93, 94):
            status = fd
            uc.emu_stop()
            return 0
        if nr != (21 if access else number) or seen >= len(expected):
            raise RuntimeError(f"{image.name} unexpected syscall {nr} after {seen} calls")
        if access:
            path, arg = fd, path
        elif fd != (-100 & MASK):
            raise RuntimeError(f"{image.name} wrong directory descriptor {fd}")
        want, result = expected[seen]
        if arg != mode or uc.mem_read(path, len(want) + 1) != want + b"\0":
            raise RuntimeError(f"{image.name} wrong mode or path at call {seen}")
        seen += 1
        return result

    emulate(image, target, syscall)
    if seen != len(expected) or status != 0:
        raise RuntimeError(f"{image.name} stopped after {seen} calls with exit {status}")


def check_page_steps(image):
    from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
    from unicorn.riscv_const import UC_RISCV_REG_SP

    touched = []
    calls = []
    status = None

    def access(uc, kind, address, size, value, data):
        touched.append((address, uc.reg_read(UC_RISCV_REG_SP)))

    def syscall(uc, nr, fd, path, *_):
        nonlocal status
        if nr == 134 and fd == 13:
            uc.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, access)
            return 0
        if nr in (93, 94):
            status = fd
            uc.emu_stop()
            return 0
        if nr != 56:
            raise RuntimeError(f"unexpected syscall {nr}")
        # The saved registers leave 32 bytes of locals above the path page.
        # Touch those locals before probing a full page below the old SP.
        sp = uc.reg_read(UC_RISCV_REG_SP)
        probe = (sp, sp + 4096)
        if probe not in touched or not any(addr == sp + 4096 for addr, _ in touched[:touched.index(probe)]):
            raise RuntimeError(f"{image.name} missing stack step before openat")
        calls.append(bytes(uc.mem_read(path, 2)))
        touched.clear()
        return -2

    emulate(image, "riscv64-linux", syscall)
    if status != 0 or calls != [b"d\0", b"p\0"]:
        raise RuntimeError(f"{image.name} got {calls} with exit {status}")


def check(qq, std, work):
    settings = dict(os.environ, QQ_STD=str(std), QQ_NO_CACHE="1")
    # Keep each longest legal path within one emulator instruction budget.
    for op, number, mode in CALLS:
        source = work / f"{op}.qq"
        source.write_text(program(op), encoding="ascii")
        for target in ("x86_64-linux", "aarch64-linux", "riscv64-linux"):
            for profile, flags in (("dev", []), ("release", ["--release"])):
                image = work / f"{op}-{target}-{profile}"
                build_verified(qq, target, source, image, *flags, env=settings)
                check_image(image, target, number, mode)
                print("PASS", image.name)
    source = work / "steps.qq"
    source.write_text("""main() int uses io alloc:
 if sys_read_dir("d")!=none: return 1
 if sys_realpath("p")!=none: return 2
 0
""", encoding="ascii")
    image = work / "riscv64-linux-path-steps"
    build_verified(qq, "riscv64-linux", source, image, "--release", env=settings)
    check_page_steps(image)
    print("PASS", image.name)


if __name__ == "__main__":
    run(check, __doc__)
