#!/usr/bin/env python3
"""A replacement SDK must control both propagated and caught call results."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner

ROOT = Path(__file__).resolve().parents[1]
STR = """parse_u64(s str) uint!badint: s.len
parse_i64_strict(s str) int!badint:
 s.len>8 else badint
 -1
"""
SOURCE = """import std/str
size(s str) uint!badint: str.parse_u64(s)?
main() int uses io:
 s=arg(1)
 n=size(s) !_: return 1
 if n!=s.len: return 2
 i=str.parse_i64_strict(s) !_: -7
 if i== -7: 0 else: 3
"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--compiler", type=Path, default=ROOT / "bin" / "qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-std-dispatch-") as tmp:
        root = Path(tmp)
        sdk = root / "std"
        sdk.mkdir()
        (sdk / "str.qq").write_text(STR)
        source = root / "main.qq"
        source.write_text(SOURCE)
        for target in ("x86_64-linux", "aarch64-linux"):
            exe = root / target
            subprocess.run([args.compiler, "build", "--release", "-t", target, "--verify-output", "-o", exe, source],
                           env=dict(os.environ, QQ_STD=str(sdk), QQ_NO_CACHE="1"), check=True)
            runner = direct_runner(target, ROOT)
            if runner is None:
                print(f"SKIP {target} execution (no runner)")
                continue
            for digits in ("123", "12345678"):
                subprocess.run([*runner, exe, digits], check=True)
            print(f"PASS {target} SDK calls")


if __name__ == "__main__":
    main()
