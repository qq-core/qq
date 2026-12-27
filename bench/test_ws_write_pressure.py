#!/usr/bin/env python3
"""Check that compiled TCP and TLS WebSocket peers progress with full send queues."""

import argparse
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "bench/fixtures/ws_write_pressure.qq"
BUFFER_BYTES = 16 * 1024


def limit_buffers(sock):
    for option in (socket.SO_SNDBUF, socket.SO_RCVBUF):
        sock.setsockopt(socket.SOL_SOCKET, option, BUFFER_BYTES)


def check(mode, binary, directory, settings):
    with (socket.socket() as listener, socket.socket() as client):
        # Set receive limits before the handshake sets each advertised window.
        for sock in (listener, client):
            limit_buffers(sock)
            sock.settimeout(5)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        client.connect(listener.getsockname())
        peer, _ = listener.accept()
        with peer:
            for sock in (client, peer):
                sock.settimeout(None)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            fds = (client.fileno(), peer.fileno())
            subprocess.run([binary, mode, *map(str, fds)], cwd=directory, env=settings,
                           pass_fds=fds, timeout=25, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--target", choices=("native", "x86_64-linux"), default="native")
    args = parser.parse_args()
    if sys.platform != "linux":
        print("SKIP write pressure fixture uses Linux TCP buffer limits")
        return
    qq = args.qq.resolve(strict=True)
    std = args.std.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="qq_ws_pressure_") as directory:
        settings = dict(os.environ, QQ_STD=str(std), QQ_NO_CACHE="1", XDG_CACHE_HOME=directory)
        flags = ["--release", "-t", args.target]
        if args.target == "x86_64-linux":
            flags.append("--verify-output")
        binary = Path(directory) / "ws_pressure"
        subprocess.run([qq, "build", *flags, "-o", binary, SOURCE], cwd=directory,
                       env=settings, timeout=120, check=True)
        for mode in ("tcp", "tls"):
            check(mode, binary, directory, settings)


if __name__ == "__main__":
    main()
