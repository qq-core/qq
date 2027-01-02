#!/usr/bin/env python3
"""Check blocking accepts, Win64 socket inheritance and TCP_NODELAY."""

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
 if tcp_accept(-1)!=-1||tcp_accept(listener.fd)!=-11: return 11
 port=listener.port()?
 io.println(f"{{port}}")
 if !listener.poll_read(5000): return 12
 use stream=listener.accept()?
 if stream.nonblock||tcp_accept(listener.fd)!=-11: return 13
 io.println("accepted")
 data byte[1]
 n=stream.read_into(data[..]) !net {{ return 14 }}
 if n!=1||data[0]!='x': return 15
 stream.set_nonblock(true)?
 if tcp_accept(stream.fd)!=-1: return 16
 io.println("read")
 0
"""


WINDOWS_OPTIONS = """import std/net

extern getsockopt(s uint,level,name i32,value,size *word) i32

extern GetHandleInformation(h uint,flags *word) i32

// The Win64 runtime marks SOCKET values with bit 62.
_socket(fd int) uint: (fd as uint)^(1<<62)

_private(fd int) bool uses mem:
 flags word=0
 assert(GetHandleInformation(_socket(fd),&flags)!=0)
 (flags&1)==0

_nodelay(fd int) bool uses mem:
 value word=0
 size word=4
 s=_socket(fd)
 // Wine returns a single byte for this BOOL. The Windows API also allows a four-byte result.
 assert(getsockopt(s,6,1,&value,&size)==0&&(size==1||size==4))
 value!=0

main() int uses io net mem:
 use ln=net.listen("127.0.0.1",0)?
 ln.set_nonblock(true)?
 port=ln.port()?
 missing=if _private(ln.fd): 0 else: 16
 for i..2:
  use tx=if i==0: net.connect("127.0.0.1",port)? else: net.connect_timeout("127.0.0.1",port,3000)?
  if !ln.poll_read(3000): return 128
  use rx=ln.accept()?
  if !_private(tx.fd): missing|=32
  if !_private(rx.fd): missing|=64
  if !_nodelay(tx.fd): missing|=1<<(i*2)
  if !_nodelay(rx.fd): missing|=2<<(i*2)
 missing as int
"""


def windows_options(qq, root, runner, flags):
    src, exe = root / "options.qq", root / "options.exe"
    src.write_text(WINDOWS_OPTIONS, encoding="ascii")
    build([qq, "build", "-t", "x86_64-windows", "--verify-output", "-lws2_32", *flags, "-o", exe, src])
    subprocess.run([*runner, exe], cwd=root, check=True, timeout=60)
    print(f"PASS x86_64-windows socket inheritance and TCP_NODELAY {'release' if flags else 'checked'}", flush=True)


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
    parser.add_argument("--wine", type=Path, help="also run Win64 stream checks under Wine")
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
        if target == "x86_64-windows" or args.wine:
            for flags in ([], ["--release"]):
                windows_options(qq, root, [args.wine.resolve()] if args.wine else [], flags)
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
                if args.wine and not signals:
                    win = root / "accept.exe"
                    build([qq, "build", "-t", "x86_64-windows", "--verify-output", *flags, "-o", win, src])
                    test(f"x86_64-windows plain {profile}", [args.wine.resolve(), win])
                if target is not None and (not signals or system == "Linux"):
                    binary = root / ("direct.exe" if system == "Windows" else "direct")
                    build([qq, "build", "-t", target, "--verify-output", *flags, "-o", binary, src])
                    test(f"{target} {mode} {profile}", [binary])


if __name__ == "__main__":
    main()
