#!/usr/bin/env python3
"""Check argument liveness across AArch64 catch result initialization."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner, verified_artifact


ROOT = Path(__file__).resolve().parents[1]
TARGET = "aarch64-linux"
SOURCE = """
type Fault=arity|other
struct Header: a uint,pad uint[16]

read(name str,argc uint) Header!Fault:
 if name.len < 2: fail other
 if argc > 0: fail arity
 h=Header{a=3}
 h

wrapper(name str,argc uint) Header!other:
 read(name,argc) !arity: Header{a=17}

main() uses io:
 valid=wrapper("good",0) !other: Header{a=29}
 matched=wrapper("good",1) !other: Header{a=29}
 unmatched=wrapper("x",0) !other: Header{a=29}
 assert(valid.a==3&&matched.a==17&&unmatched.a==29)
 puts("filtered catch forwards success and errors")
"""
EXPECTED = b"filtered catch forwards success and errors\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    qq = args.qq.resolve()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        parser.error("requires a Linux AArch64 runner")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq_a64_catch_liveness_") as tmp:
        source = Path(tmp).resolve() / "catch.qq"
        source.write_text(SOURCE, encoding="utf-8")
        for mode in ("dev", "release"):
            flags = ["--release"] if mode == "release" else []
            binary = source.with_name(mode)
            receipt = binary.with_suffix(".json")
            subprocess.run(
                [qq, "build", "-t", TARGET, "--verify-output", "--receipt", receipt, *flags, "-o", binary, source],
                cwd=ROOT, env=settings, check=True, timeout=60,
            )
            verified_artifact(receipt.read_bytes(), binary, TARGET, mode == "release")
            result = subprocess.run([*runner, binary], capture_output=True, timeout=15)
            if result.returncode != 0 or result.stdout != EXPECTED or result.stderr:
                raise SystemExit(
                    f"AArch64 {mode} catch failed with exit {result.returncode}\n"
                    f"stdout {result.stdout!r}\nstderr {result.stderr!r}"
                )
    print("PASS AArch64 catch success, matching error and propagated error in both profiles")


if __name__ == "__main__":
    main()
