#!/usr/bin/env python3
"""Check that direct Linux nonblocking accept retries EINTR and returns on EAGAIN."""

import argparse
from contextlib import ExitStack
import fcntl
import os
from pathlib import Path
import select
import shutil
import socket
import subprocess
import sys
import tempfile

from direct_linux import ROOT, TARGETS, direct_runner, fixture_receipt

SOURCE = """import std/signal

main() int uses io mem net sync:
 if !signal.install(): return 90
 fd=tcp_accept(0)
 if fd<0: return 11
 data byte[1]
 n=read_fd(fd as uint,data.ptr,1)
 _=close_fd(fd as uint)
 if n!=1||data[0]!='x': return 12
 0
"""


def check_accept(command, trace, ready, interrupted):
    with socket.socket() as listener, ExitStack() as peers:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.setblocking(False)
        flags = fcntl.fcntl(listener, fcntl.F_GETFL)
        if ready:
            peer = peers.enter_context(socket.create_connection(listener.getsockname(), timeout=5))
            peer.sendall(b"x")
            if not select.select([listener], [], [], 5)[0]:
                raise RuntimeError("connection did not reach the accept queue")
        result = subprocess.run(command, stdin=listener, capture_output=True, timeout=5)
        if fcntl.fcntl(listener, fcntl.F_GETFL) != flags:
            raise RuntimeError("accept changed the listener flags")

    calls = [row for row in trace.read_text().splitlines() if row.startswith("accept4(")]
    if interrupted and (not calls or "EINTR" not in calls[0] or "(INJECTED)" not in calls[0]):
        raise RuntimeError(f"missing EINTR injection in accept4 trace {calls!r}")
    expected = 0 if ready else 11
    if (result.returncode, result.stdout, result.stderr) != (expected, b"", b""):
        raise RuntimeError(f"expected exit {expected}, got {result.returncode}, "
                           f"stdout {result.stdout!r}, stderr {result.stderr!r}")
    if len(calls) != 1 + interrupted or any(
        not row.startswith("accept4(0, NULL, NULL, SOCK_CLOEXEC)") for row in calls
    ):
        raise RuntimeError(f"unexpected accept4 calls {calls!r}")
    if not ready and "= -1 EAGAIN " not in calls[-1]:
        raise RuntimeError(f"empty listener did not return EAGAIN in {calls[-1]!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--target", choices=TARGETS, action="append")
    args = parser.parse_args()
    strace = shutil.which("strace")
    if not strace:
        parser.error("strace is required for this Linux syscall check")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    failures = 0
    with tempfile.TemporaryDirectory(prefix="qq-accept-eintr-") as temp:
        work = Path(temp)
        source = work / "accept.qq"
        source.write_text(SOURCE)
        binary, trace = work / "accept", work / "accept.trace"
        for target in args.target or TARGETS:
            runner = direct_runner(target, ROOT)
            if runner is None:
                raise RuntimeError(f"no runner available for {target}")
            for release in (False, True):
                flags = ["--release"] if release else []
                result = subprocess.run(
                    [args.qq.resolve(), "build", "-t", target, "--verify-output", "--receipt", "-",
                     *flags, "-o", binary, source],
                    cwd=work, env=settings, stdout=subprocess.PIPE, check=True, timeout=30,
                )
                fixture_receipt(result.stdout, binary, target, release)
                for ready in (False, True):
                    for interrupted in (False, True):
                        fault = ["-e", "inject=accept4:error=EINTR:when=1"] if interrupted else []
                        command = [strace, "-qq", "-o", trace, "-e", "trace=accept4", *fault, *runner, binary]
                        label = (f"{target} {'release' if release else 'checked'} "
                                 f"{'ready' if ready else 'empty'} {'EINTR' if interrupted else 'plain'}")
                        try:
                            check_accept(command, trace, ready, interrupted)
                        except (RuntimeError, subprocess.TimeoutExpired) as error:
                            failures += 1
                            print(f"{label}: {error}", file=sys.stderr)
                        else:
                            print(f"PASS {label}", flush=True)
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
