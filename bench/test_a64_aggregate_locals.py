#!/usr/bin/env python3
"""Verify scalar replacement for AArch64 record literals."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from direct_host import build_verified, direct_runner, require_output
from validate_bins import _objdump_cmd


ROOT = Path(__file__).resolve().parents[1]
SEEDS = (0, 1, 17, 255, 256, 32768, 0x8000000000000000, 0xffffffffffffffff)
MASK = (1 << 64) - 1
SOURCE = r'''import std/io
import std/os

struct Pair: first, second uint
struct Mixed: count i16, gain f32

twist(p *uint, n uint) uint:
 for i..(1 + (n & 3)): *p = 3 * *p + n + i
 *p

ordered(a, b uint) uint:
 x = a
 p Pair = Pair{second=twist(&x,b) first=twist(&x,a)}
 (p.first ^ p.second) + x

call_live(a, b uint) uint:
 x = a
 p = Pair{first=(7*a)^b second=twist(&x,b)}
 p.first + x + 3*p.second

unused(a, b uint) uint:
 x = a
 p = Pair{first=a^b second=twist(&x,b)}
 p.first + x

change(p *Pair, b uint): p.second += b

addressed(a, b uint) uint:
 p = Pair{first=a second=b}
 change(&p, a)
 p.first ^ p.second

mixed(a, b uint) int:
 p = Mixed{gain=((a & 255) as f32)*0.5 count=(b as i16)}
 (p.count as int) + ((p.gain * 2.0) as int)

division(a, b uint) uint:
 p = Pair{
  second=a % b
  first=a / b
 }
 (p.first * 3) ^ (p.second + b)

unused_division(a, b uint) uint:
 p = Pair{
  first=a ^ b
  second=a / b
 }
 p.first

main() uses alloc io:
 if os.argv(1) == "div-zero" { print_u(division(17, 0)); return }
 if os.argv(1) == "unused-zero" { print_u(unused_division(17, 0)); return }
 inputs uint[8] = [0, 1, 17, 255, 256, 32768, 0x8000000000000000, 0xffffffffffffffff]
 for i..inputs.len:
  for j..inputs.len:
   a = inputs[i]; b = inputs[j]; divisor = b | 1
   io.println(f"{ordered(a,b)}:{call_live(a,b)}:{unused(a,b)}:{addressed(a,b)}:{mixed(a,b)}:{division(a,divisor)}:{unused_division(a,divisor)}")
'''


def twist(x, n):
    for i in range(1 + (n & 3)):
        x = (3 * x + n + i) & MASK
    return x


def expected_output():
    rows = []
    for a in SEEDS:
        for b in SEEDS:
            s = twist(a, b)
            f = twist(s, a)
            n = ((b + 32768) & 65535) - 32768
            q, r = divmod(a, b | 1)
            vals = (((f ^ s) + f) & MASK, (((7 * a & MASK) ^ b) + 4 * s) & MASK,
                    ((a ^ b) + s) & MASK, a ^ ((a + b) & MASK), n + (a & 255),
                    (3 * q & MASK) ^ ((r + (b | 1)) & MASK), a ^ (b | 1))
            rows.append(":".join(map(str, vals)))
    return "\n".join(rows) + "\n"


def run(command, env):
    return subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    qq = str(args.qq.resolve())
    runner = direct_runner("aarch64-linux", ROOT)
    if runner is None:
        parser.error("requires an AArch64 Linux runner")
    env = dict(os.environ, QQ_STD=str(ROOT / "std"))
    wants = expected_output()
    with tempfile.TemporaryDirectory(prefix="qq_a64_aggregate_") as temp:
        source = Path(temp) / "pairs.qq"
        source.write_text(SOURCE, encoding="utf-8")
        for compiler in (str(args.stage0.resolve()), qq):
            result = run([compiler, "run", "-t", "interp", source], env)
            require_output(compiler, result.returncode, result.stdout, result.stderr, wants)
        for mode in ("dev", "release"):
            binary = source.parent / mode
            flags = ["--release"] if mode == "release" else []
            build_verified(qq, "aarch64-linux", source, binary, "-g", *flags, cwd=ROOT, env=env)
            command = [*runner, binary]
            result = run(command, env)
            require_output(mode, result.returncode, result.stdout, result.stderr, wants)
            for arg, fn, fragment in (("div-zero", "division", "second=a % b"),
                                      ("unused-zero", "unused_division", "second=a / b")):
                line = next(i for i, text in enumerate(SOURCE.splitlines(), 1) if fragment in text)
                trap = run([*command, arg], env)
                if (trap.returncode <= 0 or trap.stdout or "0x10 (div0)" not in trap.stderr
                        or f"in {fn} (pairs.qq:{line})" not in trap.stderr):
                    raise AssertionError(trap)
        tool = shutil.which("aarch64-linux-gnu-objdump") or _objdump_cmd()
        select = "--disassemble-symbols" if Path(tool).name.startswith("llvm-objdump") else "--disassemble"
        cmd = [tool, "-d", f"{select}=division", binary]
        asm = subprocess.check_output(cmd, cwd=ROOT, env=env, text=True, timeout=60)
        if "<division>:" not in asm or len(re.findall(r"\budiv\s", asm)) != 1:
            raise AssertionError(asm)
        if re.search(r"\b(?:stp|ldr)\s+[^\n]*\[(?:x29|fp)(?:[\],])", asm):
            raise AssertionError(asm)
    print("PASS AArch64 scalar record literals, effects, fallback and trap locations")


if __name__ == "__main__":
    main()
