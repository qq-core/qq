#!/usr/bin/env python3
"""Check cleanup before a direct match arm observes the subject's effects."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner, verified_artifact

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "bench" / "fixtures" / "native_match_cleanup.qq"
CASES = (("left", "3\n34\n34\n7\n348\n348\n"), ("right", "5\n54\n54\n7\n1549\n549\n"))


def gate(compiler, target, work, runner):
    executable = work / "match-cleanup"
    for profile in ("debug", "release"):
        built = subprocess.run(
            [compiler, "build", f"--{profile}", "-t", target, "--verify-output", "--receipt", "-", "-o", executable, SOURCE],
            check=True, capture_output=True, timeout=90,
        )
        verified_artifact(built.stdout, executable, target, profile == "release")
        if runner is None:
            print(f"SKIP {target} {profile} execution because no runner is available")
            continue
        for argument, expected in CASES:
            result = subprocess.run([*runner, executable, argument], capture_output=True, text=True, timeout=30)
            if (result.returncode, result.stdout, result.stderr) != (0, expected, ""):
                raise AssertionError((target, profile, argument, expected, result))
        print(f"PASS {target} {profile} temporary match cleanup")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--target", required=True, choices=("aarch64-linux", "x86_64-linux"))
    parser.add_argument("--require-runner", action="store_true")
    args = parser.parse_args()
    runner = direct_runner(args.target, ROOT)
    if args.require_runner and runner is None:
        parser.error(f"a native or emulator runner for {args.target} is required")
    os.environ.update(QQ_HOME=str(ROOT), QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-native-match-cleanup-") as work:
        gate(args.qq.resolve(), args.target, Path(work), runner)


if __name__ == "__main__":
    main()
