#!/usr/bin/env python3
"""Check Linux RV64 direct trap diagnostics and release output parity."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess

from direct_host import direct_runner
from verify_receipts import build_probe, build_receipt, replay_receipt

ROOT = Path(__file__).resolve().parents[1]
TARGET = "riscv64-linux"
MAX_U64 = 18_446_744_073_709_551_615

BOUNDS = """leaf(xs const []uint, i uint) uint:
 if i == 3:
  return xs[i]
 xs[i]
outer(xs const []uint, i uint) uint:
 leaf(xs, i) + 1
main() uses io:
 xs = [7, 11, 13]
 n = args_len()
 if n == 1: print_u(outer(xs, 18_446_744_073_709_551_615))
 else:
  if n == 2: print_u(outer(xs, 3))
  else: print_u(outer(xs, 2))
"""

RECURSIVE = """boom(n uint) uint:
 if n == 0: assert(false)
 boom(n - 1) + 1
main() uint: boom(80)
"""

CALLBACK = """inc(x uint) uint: x + 1
bad(x uint) uint:
 if x == 0: assert(false)
 x + 1
dispatch(f fn(uint) uint, x uint) uint: f(x)
main() uses io:
 n = args_len()
 if n == 1: print_u(dispatch(inc, 0))
 else: print_u(dispatch(bad, 0))
"""

CLEANUP = """struct Item: a uint
Item.close():
 assert(a == 99)
consume(n uint) uint:
 m = Item{n}
 m.a + 7
main() uses io:
 print_u(consume(args_len()))
"""

CONTRACT = """safe_div(a, b uint) uint req b > 0:
 a / b
main() uses io:
 print_u(safe_div(9, 0))
"""

OOM = """reserve(n uint) uses alloc mem:
 p=alloc(n)
 free(p)

grow(n uint) uses alloc mem:
 p=alloc(1)
 q=realloc(p,n)
 free(q)

main() uses alloc io mem:
 if args_len()==1: reserve(1<<63)
 elif args_len()==2: grow(1<<63)
 else: grow(8192)
"""

SLICE = """main() uses io:
 a = [1, 2, 3]
 b = a[2..1]
 print_u(b.len)
"""


def compiler_env():
    return dict(os.environ, QQ_STD=str(ROOT / "std"))


def expect(runner, binary, args=(), *, stdout="", stderr=""):
    result = subprocess.run([*runner, binary, *args], cwd=ROOT, env=compiler_env(), capture_output=True, timeout=120)
    expected = (int(bool(stderr)), stdout.encode(), stderr.encode())
    if (result.returncode, result.stdout, result.stderr) != expected:
        raise ValueError(f"expected {expected!r}, got {result!r}")


class Fixture:
    def __init__(self, qq, probe, root, runner, name, text):
        self.runner = runner
        self.source = root / f"rv64_{name}.qq"
        self.source.write_text(text, encoding="utf-8")
        stem = f"{self.source.stem}-{TARGET}"
        self.compact = root / f"{stem}-release"
        replay_receipt(qq, probe, TARGET, self.source, self.compact, compiler_env(), cwd=ROOT)
        self.debug = []
        for release in (False, True):
            prefix = stem + ("-release" if release else "")
            ordinary = root / f"{prefix}-g"
            verified = root / f"{prefix}-debug-verified"
            flags = ["--release"] if release else []
            # Check the short -g spelling against --debug with verification enabled.
            subprocess.run([qq, "build", "-t", TARGET, "-o", ordinary, *flags, "-g", self.source],
                           cwd=ROOT, env=compiler_env(), check=True, timeout=120)
            build_receipt(qq, probe, TARGET, self.source, verified, compiler_env(),
                          release=release, debug=True, cwd=ROOT)
            image = verified.read_bytes()
            if image != ordinary.read_bytes():
                raise ValueError(f"{ordinary} and {verified} differ")
            if bytes(root) in image:
                raise ValueError(f"source directory present in {verified}")
            self.debug.append(verified)

    def success(self, args, stdout):
        for binary in (self.compact, *self.debug):
            expect(self.runner, binary, args, stdout=stdout)

    def trap(self, reason, *frames, args=(), detail="", truncated=False, bare=False):
        filename = self.source.name
        compact = f"qq trap {reason} at {filename}:{frames[0][1]}\n"
        expect(self.runner, self.compact, args, stderr=f"qq trap {reason.split()[0]}\n" if bare else compact)
        detailed = f"qq trap {reason}\n"
        if detail:
            detailed += f"  {detail}\n"
        detailed += "".join(f"  in {function} ({filename}:{line})\n" for function, line in frames)
        if truncated:
            detailed += "  ... (stack truncated)\n"
        for binary in self.debug:
            expect(self.runner, binary, args, stderr=detailed)


def check_old_compiler(old_qq, bounds):
    old_bin = bounds.source.with_name(f"rv64_bounds-old-{TARGET}-debug")
    subprocess.run([old_qq, "build", "-t", TARGET, "-g", "-o", old_bin, bounds.source],
                   cwd=ROOT, env=compiler_env(), check=True, timeout=120)
    expect(bounds.runner, old_bin, stderr="qq trap 0x05\n")
    print("PASS old compiler compact-trap failure, new compiler source-location success")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--old-qq", type=Path,
                        help="optional baseline compiler used to demonstrate the missing RV64 diagnostics")
    parser.add_argument("--proof-dir", type=Path, default=ROOT / ".proof" / "rv64_traps")
    args = parser.parse_args()
    qq = args.qq.resolve()
    root = args.proof_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        parser.error(f"no native or QEMU-user runner available for {TARGET}")
    probe = build_probe(qq, ROOT, root, compiler_env(), direct=direct_runner("x86_64-linux", ROOT) == ())

    def fixture(name, text):
        return Fixture(qq, probe, root, runner, name, text)

    bounds = fixture("bounds", BOUNDS)
    bounds.trap("0x05 (bounds)", ("leaf", 4), ("outer", 6), ("main", 10), detail=f"index {MAX_U64} >= len 3")
    bounds.trap("0x05 (bounds)", ("leaf", 3), ("outer", 6), ("main", 12), args=("one",), detail="index 3 >= len 3")
    bounds.success(("one", "two"), "14\n")
    print("PASS RV64 bounds values, source sites, release output, and debug-build identity")

    oom = fixture("oom", OOM)
    oom.trap("0x12 (oom)", ("reserve", 2), ("main", 11), bare=True)
    oom.trap("0x12 (oom)", ("grow", 7), ("main", 12), args=("x",), bare=True)
    oom.success(("x", "y"), "")
    print("PASS RV64 allocation and resize frames and ordinary release diagnostics")

    recursive = fixture("recursive", RECURSIVE)
    recursive.trap("0x01 (assert)", ("boom", 2), *([("boom", 3)] * 63), truncated=True)
    print("PASS RV64 recursive trap output, 64-frame limit, and exact truncation marker")

    callback = fixture("callback", CALLBACK)
    callback.success((), "1\n")
    callback.trap("0x01 (assert)", ("bad", 3), ("dispatch", 5), ("main", 9), args=("x",))
    print("PASS RV64 indirect-call target preservation, caller sites, and debug return path")

    fixture("cleanup", CLEANUP).trap("0x01 (assert)", ("Item.close", 3), ("consume", 6), ("main", 8))
    print("PASS RV64 implicit cleanup call source locations")
    fixture("contract", CONTRACT).trap("0x02 (req)", ("safe_div", 1), ("main", 4))
    print("PASS RV64 contract expression source location")
    fixture("slice", SLICE).trap("0x05 (bounds)", ("main", 3), detail="lo 2 > hi 1")
    print("PASS RV64 slice bounds operand detail and source location")
    print("PASS RV64 release and debug verification receipts")
    if args.old_qq:
        check_old_compiler(args.old_qq.resolve(), bounds)


if __name__ == "__main__":
    main()
