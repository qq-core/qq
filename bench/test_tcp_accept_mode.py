#!/usr/bin/env python3
"""Check that accepted streams start in blocking mode."""

import argparse
import os
import platform
from pathlib import Path
import queue
import socket
import subprocess
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """import std/io
import std/net
{signal_import}
main() int uses alloc io net sync:
{signal_install}
 use listener=net.listen("127.0.0.1",0)?
 listener.set_nonblock(true)?
 if tcp_accept(-1)>=0||tcp_accept(listener.fd)>=0: return 11
 port=listener.port()?
 io.println(f"{{port}}")
 if !listener.poll_read(5000): return 12
 use stream=listener.accept()?
 if stream.nonblock||tcp_accept(listener.fd)>=0: return 13
 io.println("accepted")
 data byte[1]
 n=stream.read_into(data[..]) !net {{ return 14 }}
 if n!=1||data[0]!='x': return 15
 io.println("read")
 0
"""


def fixture(path, signals=False):
    prefix = "import std/signal" if signals else ""
    install = " if !signal.install()||signal.take()!=0: return 10" if signals else ""
    path.write_text(SOURCE.format(signal_import=prefix, signal_install=install))


def probe(cmd):
    with subprocess.Popen(
        cmd, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, bufsize=1,
    ) as proc:
        lines = queue.Queue()

        def read_output():
            for line in proc.stdout:
                lines.put(line.strip())
            lines.put(None)

        thread = threading.Thread(target=read_output, daemon=True)
        thread.start()

        def read():
            line = lines.get(timeout=20)
            if line is None:
                raise RuntimeError(f"output ended, exit {proc.wait(timeout=2)}")
            return line

        try:
            port = int(read())
            with socket.create_connection(("127.0.0.1", port), timeout=5) as peer:
                if read() != "accepted":
                    raise RuntimeError("listener did not acknowledge the connection")
                try:
                    code = proc.wait(timeout=0.20)
                except subprocess.TimeoutExpired:
                    pass
                else:
                    raise RuntimeError(f"stream read returned before data arrived, exit {code}")
                peer.sendall(b"x")
                if read() != "read" or proc.wait(timeout=5) != 0:
                    raise RuntimeError("stream did not read the delayed byte")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            thread.join(timeout=5)


def build(cmd):
    subprocess.run(cmd, cwd=ROOT, check=True, timeout=60)


def test(label, cmd):
    probe(cmd)
    print(f"PASS {label}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", required=True, type=Path)
    parser.add_argument("--qqc", type=Path)
    args = parser.parse_args()
    qq = args.qq.resolve()
    compilers = [("Selfhost", qq)]
    if args.qqc is not None:
        compilers.append(("Stage 0", args.qqc.resolve()))
    os.environ.setdefault("QQ_STD", str(ROOT / "std"))
    system = platform.system()
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(
        platform.machine().lower(), platform.machine().lower()
    )
    target = {
        ("Darwin", "aarch64"): "aarch64",
        ("Windows", "x86_64"): "x86_64-windows",
        ("Linux", "x86_64"): "x86_64-linux",
        ("Linux", "aarch64"): "aarch64-linux",
        ("Linux", "riscv64"): "riscv64-linux",
    }.get((system, arch))
    with tempfile.TemporaryDirectory(prefix="qq-accept-mode-") as temp:
        root = Path(temp)
        for signals in (False, True) if system != "Windows" else (False,):
            mode = "signal" if signals else "plain"
            src = root / "accept.qq"
            fixture(src, signals)
            for profile in ("checked", "release"):
                flags = ["--release"] if profile == "release" else []
                for label, compiler in compilers:
                    if not signals:
                        test(f"{label} interp {profile}", [compiler, "run", "-t", "interp", *flags, src])
                    if system != "Windows":
                        c_source = root / "accept.c"
                        binary = root / "c11"
                        build([compiler, "build", "-t", "c11", *flags, "-o", c_source, src])
                        build(["cc", "-std=c11", "-O2", c_source, "-pthread", "-lm", "-o", binary])
                        test(f"{label} C11 {mode} {profile}", [binary])
                if target is not None and (not signals or system == "Linux"):
                    binary = root / ("direct.exe" if system == "Windows" else "direct")
                    build([qq, "build", "-t", target, "--verify-output", *flags, "-o", binary, src])
                    test(f"{target} {mode} {profile}", [binary])


if __name__ == "__main__":
    main()
