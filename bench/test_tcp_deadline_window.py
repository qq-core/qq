#!/usr/bin/env python3
"""Check TCP deadlines across capped polls and early empty results."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]

PROGRAM = """\
import std/net

read_case(rx *net.TcpStream,tx *net.TcpStream,mode str) int uses io net:
 early=mode in "read-early","read-early-expiry"
 expires=mode in "read-expiry","read-early-expiry"
 late=mode=="read-late"
 if !expires: _=tx.write_some("x")?
 dl=net.deadline_after(if early:7 else:15_000)?
 buf byte[1]=['z']
 n=rx.read_once_deadline(buf[..],dl) !timeout {
  if (!late&&!expires)||buf[0]!='z'||!rx.open||rx.nonblock: return 41
  if net.deadline_remaining(dl)!=0: return 42
  if late&&(rx.read_into(buf[..])?!=1||buf[0]!='x'): return 46
  return 0
 } !net {return 43}
 if late||expires||n!=1||buf[0]!='x'||!rx.open||rx.nonblock: return 44
 if net.deadline_remaining(dl)!=(if early:5 else:5000): return 45
 0

write_case(tx *net.TcpStream,rx *net.TcpStream,mode str) int uses io net:
 early=mode in "write-early","write-early-expiry"
 expires=mode in "write-expiry","write-early-expiry","write-late"
 fast=mode=="write-fast"
 if fast: tx.set_nonblock(true)?
 dl=net.deadline_after(if early:7 else:15_000)?
 buf byte[1]
 n=tx.write_str_deadline("x",dl) !net {
  if !expires||tx.open: return 51
  if net.deadline_remaining(dl)!=0: return 52
  if rx.read_into(buf[..])?!=0: return 56
  return 0
 }
 if expires||n!=1||!tx.open||tx.nonblock!=fast: return 53
 if net.deadline_remaining(dl)!=(if fast:15000 elif early:5 else:5000): return 54
 if rx.read_into(buf[..])?!=1||buf[0]!='x': return 55
 if fast:
  _=tx.write_str_deadline("y",clock_ns()) !net {
   if tx.open||tx.nonblock||tx.fd>=0||rx.read_into(buf[..])?!=0: return 57
   return 0
  }
  return 58
 0

main() int uses io net:
 mode=arg(1)
 use ln=net.listen("127.0.0.1",0)?
 tx=net.connect("127.0.0.1",ln.port()?)?
 rx=ln.accept()?
 if mode in "read-ready","read-expiry","read-early","read-early-expiry","read-late":
  return read_case(&rx,&tx,mode)?
 write_case(&tx,&rx,mode)?
"""


def check(command, preload, first_window):
    modes = [f"{direction}-{finish}" for direction in ("read", "write")
             for finish in ("ready", "expiry", "early", "early-expiry", "late")]
    for mode in [*modes, "write-fast"]:
        settings = {
            "QQ_STD": str(ROOT / "std"),
            "LD_PRELOAD": str(preload),
            "QQ_TCP_WINDOW_CASE": mode,
        }
        result = subprocess.run(
            [*command, mode], cwd=ROOT, env=settings, capture_output=True, timeout=10,
        )
        if "-early" in mode:
            windows = (7, 7, 5)
        elif mode == "write-fast":
            windows = ()
        else:
            windows = (first_window, 5000)
        expected = "".join(f"tcp deadline poll {ms}\n" for ms in windows).encode()
        if (result.returncode, result.stdout, result.stderr) != (0, b"", expected):
            raise AssertionError((mode, result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--qqc", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "linux":
        print("SKIP TCP deadline clock interposition requires Linux")
        return
    with tempfile.TemporaryDirectory(prefix="qq_tcp_deadline_") as directory:
        scratch = Path(directory)
        source, preload = scratch / "tcp.qq", scratch / "clock.so"
        source.write_text(PROGRAM)
        subprocess.run(
            ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
             ROOT / "bench/fixtures/tcp_deadline_clock.c", "-o", preload, "-ldl"],
            cwd=ROOT, check=True, timeout=20,
        )
        for compiler in (args.qq.resolve(), args.qqc.resolve()):
            check([compiler, "run", "--release", "-t", "interp", source, "--"], preload, 10000)
            executable = scratch / f"tcp-{compiler.name}"
            subprocess.run(
                [compiler, "build", "--release", "-t", "native", "-o", executable, source],
                cwd=ROOT, env={"QQ_STD": str(ROOT / "std"), "PATH": os.environ.get("PATH", os.defpath)},
                check=True, timeout=30,
            )
            check([executable], preload, 15000)
            print(f"PASS {compiler.name} TCP read and write deadline windows in interp and native")


if __name__ == "__main__":
    main()
