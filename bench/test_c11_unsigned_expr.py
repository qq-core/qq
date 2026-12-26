#!/usr/bin/env python3
"""Compile long unsigned expressions with stock C11 limits and check grouping and evaluation order."""
import argparse
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def check(qq, cc, work):
    src, c, exe = work / "chain.qq", work / "chain.c", work / "chain"
    # Mixing + and - prevents a same-operator shortcut from hiding excess nesting.
    chain = "+\n ".join(["+".join(["x+x-y"] * 8)] * 8)
    src.write_text(f"""
fold(x,y uint) uint: (
 {chain})
group(x,y,z u32) u32: ((x-(y-z))*(y+z))^((x|y)&z)
step(p *uint) uint {{ *p+=1; *p }}
main() uses io:
 n=args_len()
 print_u(fold(n,n+1))
 print_u(group(n as u32,7,3) as uint)
 print_u(n+step(&n)-step(&n)+(step(&n)-step(&n)))
 print_u(n)
""")
    subprocess.run([qq, "build", "--release", "-t", "c11", "-o", c, src], check=True, timeout=60)
    subprocess.run([cc, "-std=c11", "-O3", "-Werror=parentheses", c, "-o", exe], check=True, timeout=30)
    for n in (1, 3, 6):
        got = subprocess.check_output([exe] + ["x"] * (n - 1), timeout=10)
        group = ((n - (7 - 3)) * (7 + 3)) ^ ((n | 7) & 3)
        expected = [64 * (n - 1), group % (1 << 32), (n - 2) % (1 << 64), n + 4]
        if list(map(int, got.split())) != expected:
            raise SystemExit(f"Wrong expression result for n={n}, expected {expected}, got {got!r}")
    print("PASS long C11 chain, grouped arithmetic, bitwise operations and ordered calls")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--cc", default="clang")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        check(args.qq.resolve(), args.cc, Path(tmp))
