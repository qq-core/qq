#!/usr/bin/env python3
"""Check immediate polls and finite waits when a monotonic read fails in the interpreter."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]

PROGRAM = """import std/net

main() int uses io net:
 use ln=net.listen("127.0.0.1",0)?
 use sender=net.connect("127.0.0.1",ln.port()?)?
 use receiver=ln.accept()?
 if sender.write_some("x")?!=1: return 41
 if sys_clock_ms(true)!=1||clock_ns()!=0: return 42
 if receiver.poll_events(net.POLL_IN,0)?&net.POLL_IN==0: return 43
 for i..2:
  failed=false
  _=receiver.poll_events(net.POLL_IN,100) !net {failed=true;0}
  if !failed: return 44
  if i==0&&sys_clock_ms(true)!=2: return 45
 if sys_clock_ms(true)!=4||clock_ns()!=5_000_001: return 46
 if receiver.poll_events(net.POLL_IN,100)?&net.POLL_IN==0: return 48
 if sys_clock_ms(true)!=7||clock_ns()!=42_000_002: return 49
 buf byte[1]
 if receiver.read_into(buf[..])?!=1||buf[0]!='x': return 47
 0
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    if sys.platform != "linux":
        print("SKIP clock interposition requires Linux")
        return
    with tempfile.TemporaryDirectory(prefix="qq_poll_clock_") as directory:
        scratch = Path(directory)
        source, hook = scratch / "wait.qq", scratch / "clock.so"
        source.write_text(PROGRAM)
        subprocess.run(
            ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
             ROOT / "bench/fixtures/checked_clock.c", "-o", hook, "-ldl"],
            check=True, timeout=20,
        )
        subprocess.run(
            [args.qqc.resolve(), "run", "--release", "-t", "interp", source],
            env=dict(os.environ, QQ_STD=str(ROOT / "std"), LD_PRELOAD=str(hook)),
            check=True, timeout=30,
        )
        print("PASS interpreter keeps immediate readiness and stops on clock failure before and after EINTR, retries with the remaining 63 ms")


if __name__ == "__main__":
    main()
