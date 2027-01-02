#!/usr/bin/env python3
"""Check scalar results and callback parameters across Linux C calls."""

import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import direct_runner

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("x86_64-linux", "aarch64-linux")

# The fixture controls the unspecified upper bits of each return register.
A64_ASSEMBLY = r'''
.text
.p2align 2
.global qq_ffi_signed
.type qq_ffi_signed,%function
qq_ffi_signed:
    mov w0, #-7
    ret
.size qq_ffi_signed, .-qq_ffi_signed

.global qq_ffi_unsigned
.type qq_ffi_unsigned,%function
qq_ffi_unsigned:
    mov x0, #0x8001
    movk x0, #0x8000, lsl #16
    movk x0, #0x8000, lsl #48
    ret
.size qq_ffi_unsigned, .-qq_ffi_unsigned
.global qq_ffi_small
.type qq_ffi_small,%function
qq_ffi_small:
    mov x0, #0xc0f9
    movk x0, #0x8100, lsl #48
    ret
.size qq_ffi_small, .-qq_ffi_small

# AAPCS64 leaves bits above the result width unspecified.
.global qq_ffi_false
.type qq_ffi_false,%function
qq_ffi_false:
    mov x0, #0x8000000000000000
    ret
.size qq_ffi_false, .-qq_ffi_false

.global qq_ffi_byte
.type qq_ffi_byte,%function
.global qq_ffi_tag
.type qq_ffi_tag,%function
qq_ffi_tag:
qq_ffi_byte:
    ret
.size qq_ffi_byte, .-qq_ffi_byte
.size qq_ffi_tag, .-qq_ffi_tag

.global qq_ffi_apply
.type qq_ffi_apply,%function
qq_ffi_apply:
    mov x9, x0
    mov x0, x1
    br x9
.size qq_ffi_apply, .-qq_ffi_apply

.section .note.GNU-stack,"",%progbits
'''

# The SysV AMD64 ABI also leaves bits above the result width unspecified.
X64_ASSEMBLY = r'''
.text
.macro RESULT name, value
.globl \name
.type \name,@function
\name:
    movabs $\value, %rax
    ret
.size \name, .-\name
.endm

RESULT qq_ffi_signed, 0x11223344fffffff9
RESULT qq_ffi_unsigned, 0x8877665580008001
RESULT qq_ffi_small, 0x123456789abcdef9
RESULT qq_ffi_false, 0x8000000000000000

.global qq_ffi_byte
.type qq_ffi_byte,@function
.global qq_ffi_tag
.type qq_ffi_tag,@function
qq_ffi_tag:
qq_ffi_byte:
    mov %rdi, %rax
    ret
.size qq_ffi_byte, .-qq_ffi_byte
.size qq_ffi_tag, .-qq_ffi_tag

.global qq_ffi_apply
.type qq_ffi_apply,@function
qq_ffi_apply:
    mov %rdi, %rax
    mov %rsi, %rdi
    jmp *%rax
.size qq_ffi_apply, .-qq_ffi_apply

.section .note.GNU-stack,"",@progbits
'''

SOURCE = r'''
extern dlsym(handle *byte,name const *byte) *byte uses io mem
extern qq_ffi_signed() i32
extern qq_ffi_unsigned() u32
extern qq_ffi_small() i8
extern qq_ffi_false() bool
extern qq_ffi_byte(bits uint) bool
extern qq_ffi_apply(cb fn(bool) uint,bits uint) uint uses mem

enum Tag: Zero, One
extern qq_ffi_tag(bits uint) Tag

check_tags(addr *byte) int uses mem:
 bits=0x8000000000000001
 if qq_ffi_tag(bits)!=Tag.One: return 71
 tag=addr as fn(uint) Tag
 if tag(bits)!=Tag.One: return 72
 0

bit(value bool) uint: value as uint

// Assembly passes the full word through the ABI without a C bool conversion.
check_bytes(addr *byte) int uses mem:
 callee=addr as fn(uint) bool
 failure int=0
 for low..256:
  raw=low|0x8000000000000000
  expected=(low!=0) as uint
  if (qq_ffi_byte(raw) as uint)!=expected: failure|=1
  if (callee(raw) as uint)!=expected: failure|=2
  if qq_ffi_apply(bit,raw)!=expected: failure|=4
 failure

struct ResultFns:
 signed fn() i32
 unsigned fn() u32
 small fn() i8
 boolean fn() bool

fast_calls(sp,up,np,bp *byte) int uses mem:
 s=sp as fn() i32
 u=up as fn() u32
 n=np as fn() i8
 b=bp as fn() bool
 failure int=0
 if (s() as int)!=-7: failure|=1
 if (u() as uint)!=2147516417: failure|=2
 if (n() as int)!=-7: failure|=4
 if b(): failure|=8
 failure

general_calls(sp,up,np,bp *byte) int uses mem:
 fs=ResultFns{signed=sp as fn() i32 unsigned=up as fn() u32 small=np as fn() i8 boolean=bp as fn() bool}
 failure int=0
 if (fs.signed() as int)!=-7: failure|=16
 if (fs.unsigned() as uint)!=2147516417: failure|=32
 if (fs.small() as int)!=-7: failure|=64
 if fs.boolean(): failure|=128
 failure

main() int uses io mem:
 if (qq_ffi_signed() as int)!=-7||(qq_ffi_unsigned() as uint)!=2147516417||qq_ffi_false(): return 65
 if (qq_ffi_small() as int)!=-7: return 67
 sp=dlsym(0 as *byte,"qq_ffi_signed\0".ptr)
 up=dlsym(0 as *byte,"qq_ffi_unsigned\0".ptr)
 np=dlsym(0 as *byte,"qq_ffi_small\0".ptr)
 bp=dlsym(0 as *byte,"qq_ffi_false\0".ptr)
 if sp==0 as *byte||up==0 as *byte||np==0 as *byte||bp==0 as *byte: return 69
 addr=dlsym(0 as *byte,"qq_ffi_byte\0".ptr)
 if addr==0 as *byte: return 70
 tags=dlsym(0 as *byte,"qq_ffi_tag\0".ptr)
 if tags==0 as *byte: return 76
 result=check_tags(tags)
 if result!=0: return result
 errors=check_bytes(addr)
 if errors!=0: return 80+errors
 fast_calls(sp,up,np,bp)|general_calls(sp,up,np,bp)
'''


def run(command, *, cwd, settings):
    result = subprocess.run(command, cwd=cwd, env=settings, capture_output=True, timeout=45)
    if result.returncode:
        raise AssertionError((command, result.returncode, result.stdout, result.stderr))


def exercise(qq, target, aarch64_sysroot, *, arm_assembly=A64_ASSEMBLY, source=SOURCE,
             description="scalar results and boolean callbacks"):
    runner = direct_runner(target, ROOT)
    arm = target == "aarch64-linux"
    if runner is None or (not arm and runner):
        print(f"SKIP {target} requires native x86-64 Linux, native AArch64 Linux or qemu-aarch64")
        return
    sysroot = aarch64_sysroot if runner else Path("/")
    loader = "lib/ld-linux-aarch64.so.1" if arm else "lib64/ld-linux-x86-64.so.2"
    if not (sysroot / loader).is_file():
        print(f"SKIP {target} glibc loader is missing under {sysroot}")
        return
    prefix = "aarch64-linux-gnu-" if runner else ""
    assembler, linker = (shutil.which(prefix + tool) for tool in ("as", "ld"))
    if not assembler or not linker:
        print(f"SKIP {target} assembler and linker are required for the fixture library")
        return

    with tempfile.TemporaryDirectory(prefix="qq-elf-indirect-") as temp:
        work = Path(temp).resolve()
        (work / "returns.s").write_text(arm_assembly if arm else X64_ASSEMBLY, encoding="utf-8")
        (work / "main.qq").write_text(source, encoding="utf-8")
        (work / "empty").mkdir()
        lib = "libqq_ffi_abi.so"
        fixture_env = {"LC_ALL": "C"}
        run([assembler, "-o", "returns.o", "returns.s"], cwd=work, settings=fixture_env)
        run([linker, "-shared", "-soname", lib, "-o", lib, "returns.o"], cwd=work, settings=fixture_env)
        build_env = {"PATH": str(work / "empty"), "QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1"}
        run_env = {"LD_LIBRARY_PATH": str(work)}
        if runner:
            runner = (*runner, "-L", str(sysroot))
        for mode, flags in (("checked", ()), ("debug", ("-g",)), ("release", ("--release",))):
            exe = work / mode
            run([qq, "build", "-t", target, "--verify-output", *flags, "-lqq_ffi_abi", "-o", exe, "main.qq"],
                cwd=work, settings=build_env)
            run([*runner, exe], cwd=work, settings=run_env)
            print(f"PASS {target} {mode} {description}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--target", choices=TARGETS, action="append")
    parser.add_argument("--aarch64-sysroot", type=Path, default=Path("/usr/aarch64-linux-gnu"))
    args = parser.parse_args()
    for target in dict.fromkeys(args.target or TARGETS):
        exercise(args.qq.resolve(), target, args.aarch64_sysroot.resolve())


if __name__ == "__main__":
    main()
