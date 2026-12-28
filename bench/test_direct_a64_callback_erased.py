#!/usr/bin/env python3
"""Check AArch64 C callbacks passed through an untyped pointer."""

import argparse
from pathlib import Path

from test_direct_elf_indirect_result import ROOT, exercise

# Deliberately vary the unspecified upper bits in registers and on the stack.
ASSEMBLY = r'''
.text
.p2align 2
.global qq_call
.type qq_call,%function
qq_call:
    stp x29, x30, [sp, #-16]!
    mov x29, sp
    sub sp, sp, #16
    mov x9, x0
    mov w0, #-7
    mov x1, #0x8001
    movk x1, #0x8000, lsl #48
    mov x2, #0
    mov x3, #0
    mov x4, #0
    mov x5, #0
    mov x6, #0
    mov x7, #0
    mov w10, #-9
    mov x11, #0x8003
    movk x11, #0x8000, lsl #48
    stp x10, x11, [sp]
    blr x9
    add sp, sp, #16
    ldp x29, x30, [sp], #16
    ret
.size qq_call, .-qq_call

.section .note.GNU-stack,"",%progbits
'''

SOURCE = r'''
extern qq_call(cb *byte) i32 uses mem

callback(s i32,u u32,a,b,c,d,e,f uint,st i32,ut u32) i32:
 if (s as int)!=-7: return 71
 if (u as uint)!=32769: return 72
 if a+b+c+d+e+f!=0: return 73
 if (st as int)!=-9: return 74
 if (ut as uint)!=32771: return 75
 0

main() int uses mem:
 qq_call(callback as *byte) as int
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--aarch64-sysroot", type=Path, default=Path("/usr/aarch64-linux-gnu"))
    args = parser.parse_args()
    exercise(args.qq.resolve(), "aarch64-linux", args.aarch64_sysroot.resolve(),
             arm_assembly=ASSEMBLY, source=SOURCE, description="narrow C callback arguments through an untyped pointer")


if __name__ == "__main__":
    main()
