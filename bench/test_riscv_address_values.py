#!/usr/bin/env python3
"""Keep RISC-V addresses valid across register moves, loop increments and local bindings."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import build_verified, direct_runner, require_output

ROOT = Path(__file__).resolve().parents[1]
TARGET = "riscv64-linux"
PROGRAM = """\
step_twice(s []uint,i uint) uint:
 t=s[i..]
 u=t[i..]
 u[0]

late_read() uint:
 a uint[8]=[10,20,30,40,50,60,70,80]
 i=0
 total=0
 while i<4:
  r=&a[i]
  i+=1
  total+=*r
 total

late_write() uint:
 a uint[6]=[1,2,3,4,5,6]
 i=0
 while i<4:
  r=&a[i]
  i+=1
  *r=77
 // Include the two untouched elements in the result.
 a[0]+a[1]+a[2]+a[3]+10*a[4]+100*a[5]

main() uses io:
 a uint[8]=[10,20,30,40,50,60,70,80]
 print_u(step_twice(a[..],3))
 print_u(late_read())
 print_u(late_write())
"""


# The second call reloads a store destination after a local address has been published.
CELLS = """\
mut slots uint[2]

cell(i uint) *uint uses state:
 assert(i<2)
 &slots[i]
"""
ADDRESS = CELLS + """
enum Item: hold(uint),empty

main() uses state io mem:
 x uint[1]=[0]
 p=cell(0)
 STORE
 q=cell(1)
 *q=7
 assert(slots[0]==(&x[0]) as uint)
 print_u(slots[1])
"""

# The inlined scalar v and the caller's pair both have local ID 1.
INLINE = CELLS + """
struct Pair: n uint,m uint

pick(b bool) uint:
 v uint=0
 if b: v=1 else: v=2
 v

main() uses io state mem:
 x uint=0
 a=Pair{(&x) as uint,0}
 p=cell(0)
 n=pick(x==0)
 *p=a.n
 q=cell(1)
 *q=7
 assert(n==1 && slots[0]==(&x) as uint)
 print_u(slots[1])
"""


# Only the second word can hold the address. The call returns a store destination.
ROW = CELLS + """
struct Row: tag,addr uint
mut row Row

main() uses state io:
 x uint=0
 r=Row{11,WORD}
 trust: store(&row,r)
 q=cell(1)
 *q=7
 assert(row.tag==11 && row.addr==WORD)
 print_u(slots[1])
"""


def cases():
    yield "slices", PROGRAM, b"70\n100\n958\n", ("--debug", "--release")
    yield "inline", INLINE, b"7\n", (None, "--release")
    for name, word in (("row-number", "42"), ("row-address", "((&x) as uint)")):
        yield name, ROW.replace("WORD", word), b"7\n", (None, "--release")
    for name, store in (
        ("global", "slots[0]=ADDR"),
        ("bitwise", "v uint=0\n v|=ADDR\n *p=0^v"),
        ("swap", "v=ADDR\n n=42\n v,n=(n,v)\n *p=n"),
        ("coalesce", "v ?uint=ADDR\n *p=v ?? 42"),
        ("binding", "v ?uint=42\n for _..2:\n  if n=v: *p=n\n  v=ADDR"),
        ("match", "v=Item.hold(ADDR)\n match v:\n  Item.hold(n): *p=n\n  Item.empty: *p=42"),
        ("explicit", "s=x[..]\n *p=s.ptr as uint"),
        ("implicit", "s []uint=x\n *p=s.ptr as uint"),
    ):
        program = ADDRESS.replace("STORE", store.replace("ADDR", "((&x[0]) as uint)"))
        yield name, program, b"7\n", (None, "--release")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None and args.require_emu:
        parser.error("RV64 Linux execution requires a native host or QEMU")
    with tempfile.TemporaryDirectory(prefix="qq-riscv-address-") as directory:
        for name, program, expected, modes in cases():
            src = Path(directory) / f"{name}.qq"
            src.write_text(program)
            for mode in modes:
                profile = mode.removeprefix("--") if mode else "dev"
                label = f"{profile} RV64 {name}"
                exe = src.with_suffix(f".{profile}")
                flags = [mode] if mode else []
                build_verified(args.qq.resolve(), TARGET, src, exe, *flags, "--strict-borrows",
                               env=dict(os.environ, QQ_STD=str(ROOT / "std")))
                if name in ("row-number", "row-address"):
                    # Only the address copy needs the saved-register check before the store.
                    # The conditional branch over EBREAK is independent of the destination register.
                    guard = bytes.fromhex("63 94 0f 00 73 00 10 00")
                    if exe.read_bytes().count(guard) != int(name == "row-address"):
                        raise ValueError(f"{label} has the wrong number of checked stores")
                if runner is None:
                    print(f"SKIP {label} execution, verified artifact only")
                    continue
                p = subprocess.run([*runner, exe], timeout=10, capture_output=True)
                require_output(label, p.returncode, p.stdout, p.stderr, expected)
                print(f"PASS {label}")


if __name__ == "__main__":
    main()
