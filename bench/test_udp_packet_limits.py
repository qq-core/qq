#!/usr/bin/env python3
"""Check full-size and truncated IPv4 and IPv6 datagrams on Linux loopback."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from direct_linux import ROOT, TARGETS, programs

CASE = "net_udp_packet_limits_linux"
SOURCE = ROOT / "tests" / "qq" / f"{CASE}.qq"


def run(*command, timeout=30):
    subprocess.run(command, cwd=ROOT, timeout=timeout, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--qqc", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("requires Linux loopback payload limits")
    os.environ.update(QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq_udp_packet_limits_") as tmp:
        work = Path(tmp)
        for name, compiler, flags in (("Selfhost", args.qq, ["--strict-borrows"]),
                                      ("Stage 0", args.qqc, [])):
            compiler = compiler.resolve()
            c11, binary = work / "datagram.c", work / "datagram"
            run(compiler, "build", "--release", "-t", "c11", "-o", c11, SOURCE, timeout=60)
            run("clang", "-std=c11", "-O2", "-pthread", "-fno-strict-aliasing", c11, "-o", binary, "-lm")
            run(binary, timeout=10)
            print(f"PASS {name} C11", flush=True)
            run(compiler, "run", *flags, "--release", "-t", "interp", SOURCE, timeout=60)
            print(f"PASS {name} interpreter", flush=True)
        for target, command in zip(TARGETS, programs(args.qq.resolve(), work, (CASE,)), strict=True):
            run(*command, timeout=10)
            print(f"PASS verified {target}", flush=True)


if __name__ == "__main__":
    main()
