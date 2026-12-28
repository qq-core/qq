#!/usr/bin/env python3
"""Check multicast delivery and membership removal on the Linux loopback interface."""

import argparse
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "bench" / "fixtures" / "udp_multicast.qq"
LOOPBACK = "127.0.0.1"


def check(label, command, settings):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer, tempfile.TemporaryFile() as output:
        peer.bind((LOOPBACK, 0))
        port = peer.getsockname()[1]
        # Give concurrent runs distinct groups and keep packets on the local host.
        group = f"239.255.{port >> 8}.{port & 255}"
        peer.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(LOOPBACK))
        peer.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 0)
        peer.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        peer.settimeout(6)
        with subprocess.Popen([*command, str(port), group], cwd=ROOT, env=settings,
                              stdout=output, stderr=subprocess.STDOUT) as program:
            try:
                message, address = peer.recvfrom(32)
                if message != b"joined" or address[0] != LOOPBACK:
                    raise ValueError((message, address))
                peer.sendto(b"multicast", (group, address[1]))
                if peer.recvfrom(32) != (b"left", address):
                    raise ValueError("missing leave receipt")
                peer.sendto(b"multicast", (group, address[1]))
                peer.sendto(b"f", address)
                if program.wait(timeout=6):
                    raise ValueError(f"exit {program.returncode}")
            except (ValueError, OSError, subprocess.TimeoutExpired) as error:
                if program.poll() is None:
                    program.kill()
                    program.wait()
                output.seek(0)
                raise AssertionError(f"{label}: {error}\n{output.read().decode(errors='replace')}") from error
    print(f"PASS {label}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--qqc", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "linux" or platform.machine() != "x86_64":
        parser.error("requires Linux x86-64")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq_udp_multicast_") as tmp:
        work = Path(tmp)
        qq = args.qq.resolve()
        direct = work / "direct"
        subprocess.run([qq, "build", "--release", "--verify-output", "-t", "x86_64-linux", "-o", direct, SOURCE],
                       cwd=ROOT, env=settings, check=True, timeout=45)
        check("direct x86-64", [direct], settings)
        c11 = work / "multicast.c"
        binary = work / "multicast"
        for name, compiler in (("Selfhost", qq), ("Stage 0", args.qqc.resolve())):
            subprocess.run([compiler, "build", "--release", "-t", "c11", "-o", c11, SOURCE],
                           cwd=ROOT, env=settings, check=True, timeout=45)
            subprocess.run(["clang", "-std=c11", "-O2", "-pthread", "-fno-strict-aliasing", c11, "-o", binary, "-lm"],
                           check=True, timeout=45)
            check(f"{name} C11", [binary], settings)
            check(f"{name} interpreter", [compiler, "run", "--release", "-t", "interp", SOURCE, "--"], settings)


if __name__ == "__main__":
    main()
