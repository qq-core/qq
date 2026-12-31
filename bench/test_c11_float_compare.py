#!/usr/bin/env python3
"""Check C11 comparisons that promote an f32 operand to f64."""

import argparse
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """mut calls = 0
pick(v f64) f64 uses state { calls += 1; v }
main() uses state:
 x f32 = 0.1
 assert(!(x == (0.1 as f64)))
 assert(!((0.1 as f64) == x))
 assert(x != (0.1 as f64))
 assert((0.1 as f64) != x)
 assert(!(x < (0.1 as f64)))
 assert((0.1 as f64) < x)
 assert(!(x <= (0.1 as f64)))
 assert((0.1 as f64) <= x)
 assert(x > (0.1 as f64))
 assert(!((0.1 as f64) > x))
 assert(x >= (0.1 as f64))
 assert(!((0.1 as f64) >= x))
 assert(x == (0.1 as f32) && (0.1 as f32) == x)
 half f32 = 0.5
 assert(half == 0.5 && 0.5 == half)
 assert(x == ((0.1 as f32) as f64) && ((0.1 as f32) as f64) == x)
 assert((0.1 as f64) < x < (0.2 as f64))
 assert(!(x == (0.1 as f64) == (0.1 as f64)))
 assert(!(x in (0.1 as f64)))
 assert(!((0.1 as f64) in x))
 assert((x in 0.1 as f64,x))
 assert(!(x in 0.1 as f64,pick(0.2)))
 assert(calls == 1)
 assert((x in x, pick(0.2)))
 assert(calls == 1)
"""


def check(compiler, clang, root):
    source = root / "compare.qq"
    source.write_text(SOURCE, encoding="utf-8")
    for profile, optimization in (((), "-O0"), (("--release",), "-O2")):
        c, exe = root / "compare.c", root / "compare.exe"
        subprocess.run([compiler, "build", *profile, optimization, "-t", "c11", "-o", c, source],
                       check=True, timeout=60)
        subprocess.run([clang, "-std=c11", optimization, "-Werror=literal-range", c, "-o", exe, "-lm"],
                       check=True, timeout=30)
        subprocess.run([exe], check=True, timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--clang", default="clang")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-c11-float-compare-") as tmp:
        for compiler in (args.qqc, args.qq):
            check(compiler.resolve(), args.clang, Path(tmp))
    print("PASS mixed float C11 comparisons, chains and membership")


if __name__ == "__main__":
    main()
