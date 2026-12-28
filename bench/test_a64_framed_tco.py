#!/usr/bin/env python3
"""Check AArch64 tail recursion with a frame for an indirect call."""
import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import verified_artifact

ROOT = Path(__file__).resolve().parents[1]
TARGET = "aarch64-linux"
SOURCE = """_linear(n uint) uint: n * 3 + 1
_shifted(n uint) uint: n ^ 71
mut _term fn(uint) uint = _linear

sum_to(n, limit, base uint) uint uses state:
 if n <= limit: return base
 if (n & 7) == 0: return sum_to(n - 1, limit, base + 3)
 _term(n) + sum_to(base=base + 5, n=n - 1, limit=limit)

main() uses io state:
 if arg(2).len != 0: _term = _shifted
 n = if arg(1) == "base": 6 elif arg(1) == "short": 27 else: 200000
 print_u(sum_to(n, 6, 83))
"""


def expected(n, alternate):
    total = 83
    for k in range(n, 6, -1):
        if k % 8:
            total += 5 + (k ^ 71 if alternate else k * 3 + 1)
        else:
            total += 3
    return f"{total}\n".encode()


def check(qq, runner, temp):
    source = temp / "sum.qq"
    source.write_text(SOURCE)
    for release in (False, True):
        image = temp / ("release" if release else "checked")
        receipt = image.with_suffix(".json")
        flags = ["--release"] if release else []
        subprocess.run([qq, "build", *flags, "-t", TARGET, "--verify-output", "--receipt", receipt,
                        "-o", image, source], check=True, timeout=30)
        verified_artifact(receipt.read_bytes(), image, TARGET, release)
        for mode, n in (("base", 6), ("short", 27), ("long", 200000)):
            for alternate in (False, True):
                proc = subprocess.run([runner, "-s", "262144", image, mode, "alt" if alternate else ""],
                                      capture_output=True, timeout=10)
                if proc.returncode or proc.stderr or proc.stdout != expected(n, alternate):
                    raise RuntimeError(f"{image.name}/{mode}/{alternate}: {proc}")
    print("PASS AArch64 verified mixed tail recursion with a 256 KiB stack")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    runner = shutil.which("qemu-aarch64") or shutil.which("qemu-aarch64-static")
    if runner is None:
        parser.error("qemu-aarch64 is required")
    with tempfile.TemporaryDirectory(prefix="qq_a64_framed_tco_") as temp:
        check(args.qq.resolve(), runner, Path(temp).resolve())
