#!/usr/bin/env python3
"""Check pointer slice order when the source has no length."""

import argparse
import os
from pathlib import Path
import shutil
import tempfile

from direct_host import direct_runner, verified_artifact
from test_release_traps import ROOT, TARGETS, run
from test_rv32_raw_entry import EBREAK, WFI, observe, raw_emulator

SOURCE = """\
width(p *byte,lo,hi uint) uint uses mem: trust { p[lo..hi].len }
view(p *byte,lo,hi uint) []byte uses mem: trust { p[lo..hi] }
take(s const []byte) uint: s.len
pair(p *byte,lo,hi uint) uint uses mem: trust { take(p[lo..hi]) }
first(p *byte,lo,hi uint) uint uses mem:
 trust:
  for x in p[lo..hi]: return x as uint
  0
narrow(p *byte,i byte) uint uses mem: trust { take(p[i..i+2]) }
wrap(p *byte,i uint) uint uses mem: trust { take(p[i..i+0xffffffffffffffff]) }
equal(p *byte,lo,hi uint) uint uses mem:
 if trust { p[lo..hi] as str=="abcdefghijklmnopq" }: 1 else: 0
step(log *uint,i uint) uint:
 *log=*log*10+i
 i
ordered(p *byte,n uint) uint uses mem:
 log uint=0
 size=trust { p[step(&log,1)..step(&log,3)].len }
 prefix=trust { p[..n].len+p[0..n].len }
 log+size+prefix+width(p,n,n)+view(p,n,5).len+pair(p,n,6)+first(p,n,2)
main() uses io mem:
 a byte[256]
 a[1]=5
 p=&a[0]
 n=args_len()
 if n==1: print_u(ordered(p,n))
 elif n==2: print_u(width(p,3,1))
 elif n==3: print_u(view(p,3,1).len)
 elif n==4: print_u(pair(p,3,1))
 elif n==5: print_u(first(p,3,1))
 elif n==6: print_u(narrow(p,254))
 elif n==7: print_u(wrap(p,3))
 else: print_u(equal(p,3,1))
"""
CASES = ("length", "return", "argument", "iteration", "narrow addition", "uint addition", "string comparison")


def check(qq, src, target, runner, profile):
    exe = src.parent / target
    flags = [] if target == "native" else ["--verify-output", "--receipt", "-"]
    built = run(qq, "build", "-t", target, f"--{profile}", "--strict-borrows", *flags, "-o", exe, src)
    if flags:
        verified_artifact(built.stdout, exe, target, profile == "release")
    if runner is None:
        print(f"SKIP {target} execution, checked artifact only")
        return
    valid = run(*runner, exe)
    if (valid.stdout, valid.stderr) != (b"31\n", b""):
        raise AssertionError((target, profile, "ordered", valid))
    for count, case in enumerate(CASES, 1):
        result = run(*runner, exe, *(["x"] * count), check=False)
        reason = b"qq trap 0x00000005" if target == "wasm32-wasi" else b"qq trap 0x05 (bounds)"
        if result.returncode != 1 or result.stdout or not result.stderr.startswith(reason):
            raise AssertionError((target, profile, case, result))
    print(f"PASS {target} {profile} ordered, empty and reversed pointer slices")


def rv32_checks(qq, src, emulator):
    image = src.with_suffix(".bin")
    # Each bound can exceed one word even when its low word looks valid.
    cases = (("..hi", 5), ("0..hi", 5), ("lo..hi", 5), ("lo..4", 5), ("lo..3/z", 16), ("2..4", None))
    for profile in ("debug", "release"):
        for bounds, trap in cases:
            src.write_text(f"""\
width(p *byte,lo,hi,z uint) uint uses mem: trust {{ p[{bounds}].len }}
main() word uses mem:
 a byte[8]
 width(&a[0],0x100000002,0x100000004,0) as word
""")
            built = run(qq, "build", "-t", "riscv32-raw", "--freestanding", f"--{profile}", "--strict-borrows",
                        "--verify-output", "--receipt", "-", "-o", image, src)
            verified_artifact(built.stdout, image, "riscv32-raw", profile == "release")
            if emulator:
                _, op, regs = observe(emulator, image, src.parent, 0, False)
                expected = (WFI, 2) if trap is None else (EBREAK, trap)
                if (op, regs["a0"]) != expected:
                    raise AssertionError((profile, bounds, op, regs["a0"]))
        print(f"PASS riscv32-raw {profile} {'bounds and evaluation order' if emulator else 'artifacts only'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-emu", action="store_true", help="require QEMU for RV32 execution")
    args = parser.parse_args()
    os.environ.update(QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    runners = {"native": (), **{t: direct_runner(t, ROOT) for t in TARGETS}}
    runners["wasm32-wasi"] = ("wasmtime",) if shutil.which("wasmtime") else None
    with tempfile.TemporaryDirectory(prefix="qq-pointer-slice-") as folder:
        src = Path(folder).resolve() / "main.qq"
        src.write_text(SOURCE)
        for target, runner in runners.items():
            for profile in ("debug", "release"):
                check(args.qq.resolve(), src, target, runner, profile)
        rv32_checks(args.qq.resolve(), src, raw_emulator(parser, args.require_emu))


if __name__ == "__main__":
    main()
