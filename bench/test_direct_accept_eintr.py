#!/usr/bin/env python3
"""Check direct Linux accept after interruption and stale listener readiness."""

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
import std/context
import std/net
import std/time

main() int uses alloc io mem net sync:
 if !signal.install(): return 90
 if args_len()>1:
  nb=args_len()==2
  use ln=net.TcpListener{fd=0 open=true nonblock=nb}
  use ctx=context.with_timeout(none,time.from_ms(3000))
  use stream=ln.accept_context(&ctx) !net {return 11} !_: return 91
  if stream.nonblock||ln.nonblock!=nb: return 92
  data byte[1]
  if stream.read_into(data[..])?!=1||data[0]!='x': return 93
  return 0
 fd=tcp_accept(0)
 if fd<0: return 11
 data byte[1]
 n=read_fd(fd as uint,data.ptr,1)
 _=close_fd(fd as uint)
 if n!=1||data[0]!='x': return 12
 0
"""


def check_accept(command, trace, ready, error, blocking):
    with socket.socket() as listener, ExitStack() as peers:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.setblocking(blocking)
        flags = fcntl.fcntl(listener, fcntl.F_GETFL)
        if ready:
            peer = peers.enter_context(socket.create_connection(listener.getsockname(), timeout=5))
            peer.sendall(b"x")
            if not select.select([listener], [], [], 5)[0]:
                raise RuntimeError("connection did not reach the accept queue")
        result = subprocess.run(command, stdin=listener, capture_output=True, timeout=5)
        if fcntl.fcntl(listener, fcntl.F_GETFL) != flags:
            raise RuntimeError("accept changed the listener flags")

    rows = trace.read_text().splitlines()
    positions = [i for i, row in enumerate(rows) if row.startswith("accept4(")]
    calls = [rows[i] for i in positions]
    if error and (not calls or error not in calls[0] or "(INJECTED)" not in calls[0]):
        raise RuntimeError(f"missing {error} in accept4 trace {calls!r}")
    expected = 0 if ready and error != "EMFILE" else 11
    if (result.returncode, result.stdout, result.stderr) != (expected, b"", b""):
        raise RuntimeError(f"expected exit {expected}, got {result.returncode}, "
                           f"stdout {result.stdout!r}, stderr {result.stderr!r}")
    if len(calls) != 1 + (error in ("EINTR", "EAGAIN")) or any(
        not row.startswith("accept4(0, NULL, NULL, SOCK_CLOEXEC)") for row in calls
    ):
        raise RuntimeError(f"unexpected accept4 calls {calls!r}")
    if error == "EAGAIN" and not any(
        row.startswith(("poll(", "ppoll(")) and "fd=0, events=POLLIN" in row
        for row in rows[positions[0]+1:positions[1]]
    ):
        raise RuntimeError(f"no listener wait between accepts {rows!r}")
    if not ready and "= -1 EAGAIN " not in calls[-1]:
        raise RuntimeError(f"empty listener did not return EAGAIN in {calls[-1]!r}")


def cases():
    for ready in (False, True):
        for error in (None, "EINTR"):
            yield ready, error, False
    for blocking in (False, True):
        for error in ("EAGAIN", "EMFILE"):
            yield True, error, blocking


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
                for ready, error, blocking in cases():
                    fault = ["-e", f"inject=accept4:error={error}:when=1"] if error else []
                    command = [strace, "-qq", "-o", trace, "-e", "trace=accept4,poll,ppoll", *fault, *runner, binary]
                    if error in ("EAGAIN", "EMFILE"):
                        command.append("context")
                        if blocking:
                            command.append("blocking")
                    label = (f"{target} {'release' if release else 'checked'} "
                             f"{'ready' if ready else 'empty'} {error or 'plain'} "
                             f"{'blocking' if blocking else 'nonblocking'}")
                    try:
                        check_accept(command, trace, ready, error, blocking)
                    except (RuntimeError, subprocess.TimeoutExpired) as exc:
                        failures += 1
                        print(f"{label}: {exc}", file=sys.stderr)
                    else:
                        print(f"PASS {label}", flush=True)
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
