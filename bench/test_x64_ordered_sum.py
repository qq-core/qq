#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check that a rejected x86-64 sum prefix leaves the scalar range intact."""
import argparse
from contextlib import nullcontext
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from direct_host import direct_runner, verified_artifact, wine_drive

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "bench/fixtures/x64_ordered_sum.qq"
LINUX = "x86_64-linux"
WINDOWS = "x86_64-windows"


def fail_wine(message):
    raise RuntimeError(message)


def run_cases(runner, image, target, profile):
    good = subprocess.run([*runner, image], capture_output=True, timeout=20)
    if (good.returncode, good.stdout, good.stderr) != (0, b"", b""):
        raise RuntimeError(f"{target} {profile} ordered sums: {good}")
    trap = subprocess.run([*runner, image, "bounds"], capture_output=True, timeout=20)
    if (trap.returncode, trap.stdout) != (1, b"") or not trap.stderr.startswith(b"qq trap 0x05"):
        raise RuntimeError(f"{target} {profile} bounds check: {trap}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    ap.add_argument("--wine", type=Path, help="optional Win64 runner with an initialized Wine prefix")
    args = ap.parse_args()
    compiler = args.qq.resolve()
    win_runner = direct_runner(WINDOWS, ROOT)
    keep_wine = nullcontext()
    if win_runner is None and args.wine:
        wine = args.wine.resolve()
        win_runner = (wine,)
        keep_wine = wine_drive(wine, fail_wine)
    os.environ.setdefault("QQ_STD", str(ROOT / "std"))
    with keep_wine, TemporaryDirectory(prefix="qq-x64-ordered-sum-") as directory:
        work = Path(directory).resolve()
        for target, runner in ((LINUX, direct_runner(LINUX, ROOT)), (WINDOWS, win_runner)):
            image, receipt = work / "sum.exe", work / "receipt.json"
            for profile, opts in (("checked", ()), ("release", ("--release",))):
                subprocess.run([compiler, "build", *opts, "-t", target, "--verify-output",
                                "--receipt", receipt, "-o", image, SOURCE], check=True, timeout=30)
                verified_artifact(receipt.read_bytes(), image, target, profile == "release")
                if runner is not None:
                    run_cases(runner, image, target, profile)
            action = "verified and ran" if runner is not None else "verified without a runner"
            print(f"PASS {target} ordered sums and bounds ({action}, checked and release)")


if __name__ == "__main__":
    main()
