#!/usr/bin/env python3
"""Check source basenames and control bytes in Linux direct trap labels."""

import argparse
import os
import subprocess
import tempfile
from pathlib import Path

from direct_host import direct_runner, verified_artifact

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("x86_64-linux", "aarch64-linux", "riscv64-linux")
SOURCE_NAME = "".join(chr(byte) for byte in range(1, 32)) + "\x7f.qq"
SAFE_NAME = "?" * 32 + ".qq"
BACKSLASH_NAME = r"left\right.qq"


def run_case(qq, runner, source, target, *, debug, baseline=False):
    exe = source.parent / f"trap-{target}"
    flags = ["-g"] if debug else []
    if not baseline:
        flags += ["--receipt", "-"]
    result = subprocess.run(
        [qq, "build", "--release", "-t", target, "--verify-output", *flags, "-o", exe, source],
        cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")), stdout=subprocess.PIPE, check=True, timeout=60,
    )
    if not baseline:
        verified_artifact(result.stdout, exe, target, True)
    return subprocess.run([*runner, exe], cwd=ROOT, capture_output=True, timeout=60)


def check_labels(qq, runner, td, target):
    for name, label in ((SOURCE_NAME, SAFE_NAME), (BACKSLASH_NAME, BACKSLASH_NAME)):
        source = td / name
        source.write_text("inner() int:\n assert(false)\nmain() int:\n inner()\n", encoding="utf-8")
        compact = f"qq trap 0x01 (assert) at {label}:2\n"
        detailed = f"qq trap 0x01 (assert)\n  in inner ({label}:2)\n  in main ({label}:4)\n"
        for debug, expected in ((False, compact), (True, detailed)):
            result = run_case(qq, runner, source, target, debug=debug)
            if (result.returncode, result.stdout, result.stderr) != (1, b"", expected.encode()):
                raise ValueError(f"{target} expected {expected!r}, got {result!r}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--old-qq", type=Path)
    args = parser.parse_args()
    if os.name != "posix":
        print("SKIP direct trap labels require POSIX control-byte filenames")
        return
    with tempfile.TemporaryDirectory(prefix="qq_x64_traps_") as temp:
        td = Path(temp)
        for target in TARGETS:
            runner = direct_runner(target, ROOT)
            if runner is None:
                print(f"SKIP {target} trap labels require a direct runner")
                continue
            check_labels(args.qq.resolve(), runner, td, target)
            if args.old_qq is not None and target == TARGETS[0]:
                old = run_case(args.old_qq.resolve(), runner, td / SOURCE_NAME, target, debug=True, baseline=True)
                if old.returncode != 1 or old.stdout or b"\x01" not in old.stderr:
                    raise ValueError(f"expected the original control byte in the old diagnostic, got {old!r}")
            print(f"PASS {target} trap labels preserve POSIX basenames and sanitize C0 and DEL bytes")


if __name__ == "__main__":
    main()
