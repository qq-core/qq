#!/usr/bin/env python3
"""An interrupted UDP packet attempt must yield before retrying."""

import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = '''import std/net

main() int uses io net:
 use tx=net.udp_bind("127.0.0.1",0)?
 use rx=net.udp_bind("127.0.0.1",0)?
 tx.connect(rx.local_addr()?)?
 rx.connect(tx.local_addr()?)?
 until=net.deadline_after(5000)?
 if arg(1)=="send":
  n=tx.try_send("skip") !wouldblock {0} !net {return 41}
  if n!=0||rx.poll_events(net.POLL_IN,0)?!=0: return 42
 assert(tx.send("x",until)?==1)
 assert(rx.poll_events(net.POLL_IN,1000)?&net.POLL_IN!=0)
 buf byte[2]=[7,9]
 if arg(1)=="receive":
  blocked=false
  _=rx.try_receive(buf[..]) !wouldblock {blocked=true;net.Datagram{}} !net {return 43}
  if !blocked||buf[0]!=7: return 44
 packet=rx.receive(buf[..],until)?
 assert(packet.n==1&&!packet.truncated&&buf[0]=='x'&&buf[1]==9)
 assert(rx.poll_events(net.POLL_IN,0)?==0)
 0
'''


def exercise(command, folder):
    for mode, calls in (("send", "sendto"), ("receive", "recvmsg,recvfrom")):
        log = folder / "interrupt.log"
        result = subprocess.run(
            ["strace", "-qq", "-o", log, "-e", "trace=" + calls, "-e",
             f"inject={calls}:error=EINTR:when=1..3", *command, mode],
            cwd=ROOT, timeout=30, capture_output=True,
        )
        trace = log.read_text()
        if result.returncode or result.stderr or trace.count("INJECTED") != 3:
            raise AssertionError((mode, result, trace))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--qqc", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "linux" or not shutil.which("strace"):
        print("SKIP UDP interruption requires Linux and strace")
        return
    os.environ["QQ_STD"] = str(ROOT / "std")
    with tempfile.TemporaryDirectory(prefix="qq_udp_interrupt_") as directory:
        folder = Path(directory)
        source, output = folder / "udp.qq", folder / "udp"
        source.write_text(PROGRAM)
        host = platform.machine()
        for compiler in (args.qqc.resolve(), args.qq.resolve()):
            exercise([compiler, "run", "--release", "-t", "interp", source, "--"], folder)
            targets = ["native"]
            if compiler == args.qq.resolve() and host in ("x86_64", "aarch64", "riscv64"):
                targets.append(host + "-linux")
            for target in targets:
                subprocess.run([compiler, "build", "--release", "-t", target, "-o", output, source],
                               cwd=ROOT, check=True, timeout=60)
                exercise([output], folder)
            print(f"PASS {compiler.name} interrupted UDP send and receive in interp and {', '.join(targets)}")


if __name__ == "__main__":
    main()
