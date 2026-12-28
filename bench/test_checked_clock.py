#!/usr/bin/env python3
"""Check interpreter clock failures, timed waits and pre-epoch wall time on Linux."""

import argparse
import os
import platform
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]

PROGRAM = """import std/net

_timed_fails(port uint) bool uses io net:
 use unexpected=net.connect_timeout("127.0.0.1",port,100) !net: return true
 false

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
"""

# These hosts use the same checked clock for interrupted polls and nonblocking connects.
DIAL = """ // Fail at the start, before poll, then after EINTR. Recovery must retain a single budget.
 p=ln.port()?
 if sys_clock_ms(true)!=8||!_timed_fails(p): return 50
 if sys_clock_ms(true)!=9||!_timed_fails(p): return 51
 if sys_clock_ms(true)!=11||!_timed_fails(p): return 52
 if sys_clock_ms(true)!=13: return 53
 use fresh=net.listen("127.0.0.1",0)?
 use client=net.connect_timeout("127.0.0.1",fresh.port()?,100)?
 use peer=fresh.accept()?
 if sys_clock_ms(true)!=16||client.write_some("y")?!=1: return 54
 if peer.read_into(buf[..])?!=1||buf[0]!='y': return 55
 0
"""


NEGATIVE_MONOTONIC = """main() int uses io:
 if sys_clock_ms(true)!=1||sys_clock_ms(false)!=-1250: return 61
 if clock_ns()!=0: return 62
 0
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    if sys.platform != "linux" or sys.maxsize <= 2**32:
        print("SKIP clock interposition requires 64-bit Linux")
        return
    with tempfile.TemporaryDirectory(prefix="qq_poll_clock_") as directory:
        scratch = Path(directory)
        source, hook = scratch / "wait.qq", scratch / "clock.so"
        dial = platform.machine() in ("x86_64", "aarch64", "riscv64")
        source.write_text(PROGRAM + (DIAL if dial else " 0\n"))
        subprocess.run(
            ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
             ROOT / "bench/fixtures/checked_clock.c", "-o", hook, "-ldl"],
            check=True, timeout=20,
        )
        command = [args.qqc.resolve(), "run", "--release", "-t", "interp"]
        env = dict(os.environ, QQ_STD=str(ROOT / "std"), LD_PRELOAD=str(hook))
        malformed = scratch / "malformed.qq"
        malformed.write_text(NEGATIVE_MONOTONIC)
        subprocess.run(command + [malformed], env=dict(env, QQ_TEST_NEGATIVE_MONOTONIC="1"), check=True, timeout=30)
        print("PASS interpreter rejects negative monotonic seconds and preserves pre-epoch wall time")
        subprocess.run(command + [source], env=env, check=True, timeout=30)
        print("PASS immediate and timed polls preserve the remaining 63 ms and stop on clock failure")
        if dial:
            print("PASS timed TCP connects share the same clock and interrupted wait behavior")


if __name__ == "__main__":
    main()
