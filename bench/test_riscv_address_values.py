#!/usr/bin/env python3
"""Keep RISC-V addresses valid across register moves and loop increments."""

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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None and args.require_emu:
        parser.error("RV64 Linux execution requires a native host or QEMU")
    with tempfile.TemporaryDirectory(prefix="qq-riscv-address-") as directory:
        src = Path(directory) / "address.qq"
        src.write_text(PROGRAM)
        for profile in ("debug", "release"):
            exe = src.with_name(profile)
            build_verified(args.qq.resolve(), TARGET, src, exe, f"--{profile}", "--strict-borrows",
                           env=dict(os.environ, QQ_STD=str(ROOT / "std")))
            if runner is None:
                print(f"SKIP {profile} RV64 execution, verified artifact only")
                continue
            p = subprocess.run([*runner, exe], timeout=10, capture_output=True)
            require_output(profile, p.returncode, p.stdout, p.stderr, b"70\n100\n958\n")
            print(f"PASS {profile} RV64 consecutive slices, delayed load and store")


if __name__ == "__main__":
    main()
