#!/usr/bin/env python3
"""Check TCP and HTTP deadlines across capped and early empty polls."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from select import select
import signal
import socket
import subprocess
import sys
import tempfile
import time

from linux_clock import _static_elf

ROOT = Path(__file__).resolve().parents[1]

PROGRAM = """\
import std/h2
import std/http
import std/io
import std/net
import std/signal
import std/str: parse_u64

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
 error=mode=="write-error"
 fast=mode=="write-fast"
 if fast: tx.set_nonblock(true)?
 dl=net.deadline_after(if early:7 else:15_000)?
 buf byte[1]
 n=tx.write_str_deadline("x",dl) !net {
  if (!expires&&!error)||tx.open||tx.nonblock||tx.fd>=0: return 51
  if net.deadline_remaining(dl)!=(if error:5000 else:0): return 52
  if rx.read_into(buf[..])?!=0: return 56
  return 0
 }
 if expires||error||n!=1||!tx.open||tx.nonblock!=fast: return 53
 remaining int=if fast:15000 elif early:5 elif mode=="write-retry":4999 else:5000
 if net.deadline_remaining(dl)!=remaining: return 54
 if rx.read_into(buf[..])?!=1||buf[0]!='x': return 55
 if fast:
  _=tx.write_str_deadline("y",clock_ns()) !net {
   if tx.open||tx.nonblock||tx.fd>=0||rx.read_into(buf[..])?!=0: return 57
   return 0
  }
  return 58
 0

upload_case(mode str) int uses alloc io mem net:
 port=parse_u64(arg(2)) !badint: return 61
 cfg=h2.default_config()
 cfg.set_window_update(0)
 use client=h2.connect_h2c_timeout("127.0.0.1",port,&cfg,2000)?
 io.println(f"{tcp_local_port(client.c.fd)}")
 if !client.c.poll_read(2000): return 62
 req=h2.request("POST","one.test","http","/")
 req.set_body("upload")
 expires=mode=="upload-early-expiry"
 start=clock_ns()
 live=mode=="upload-live"
 reply=client.send_timeout(&cfg,&req,0,if live:2000 else:7) !net {
  if expires&&clock_ns()-start==7_000_000&&client.dead&&!client.c.open: return 0
  return 63
 }
 if expires||(!live&&clock_ns()-start!=2_000_000)||client.dead||reply.status!=200: return 64
 0

idle_case(mode str) int uses alloc io mem net sync:
 use sv=http.serve_listen("127.0.0.1",0)?
 use tx=net.connect("127.0.0.1",sv.port()?)?
 use conn=sv.accept_conn()?
 early=mode in "idle-early","idle-early-expiry"
 expires=mode in "idle-expiry","idle-early-expiry","idle-late"
 shutdown=mode=="idle-signal"
 if shutdown:
  if !signal.install(): return 71
  io.println("ready")
 elif !expires||mode=="idle-late":
  _=tx.write_str("GET /ready HTTP/1.1\\r\\nHost: one.test\\r\\n\\r\\n")?
 budget int=if early||mode=="idle-late":7 else:15_000
 start=clock_ns()
 req=conn.read_req(0,budget) !timeout {
  if !expires||!conn.is_open()||clock_ns()-start!=budget as uint*1_000_000: return 72
  return 0
 } !net {
  if shutdown&&signal.take()==signal.SIGTERM&&conn.is_open(): return 0
  return 73
 }
 if expires||shutdown||req.path()!="/ready"||!conn.is_open(): return 74
 0

// A static interpreter has no dynamic loader. Check the real clock and socket state.
read_expired(rx *net.TcpStream,limit uint) bool uses io net:
 buf byte[1]=['z']
 _=rx.read_once_deadline(buf[..],limit) !timeout {
  return net.deadline_remaining(limit)==0&&buf[0]=='z'&&rx.open&&!rx.nonblock
 } !net {return false}
 false

live_case(rx *net.TcpStream,tx *net.TcpStream) int uses io net:
 if !read_expired(rx,net.deadline_after(7)?): return 81
 dl=net.deadline_after(15_000)?
 if tx.write_str_deadline("x",dl)?!=1||tx.nonblock||!rx.poll_read(2000): return 82
 if !read_expired(rx,clock_ns()): return 83
 buf byte[1]
 n=rx.read_once_deadline(buf[..],dl) !_ {return 84}
 if n!=1||buf[0]!='x'||rx.nonblock||net.deadline_remaining(dl)<=0: return 85
 _=tx.write_str_deadline("y",clock_ns()) !net {
  if tx.open||tx.nonblock||tx.fd>=0||rx.read_into(buf[..])?!=0: return 86
  return 0
 }
 87

main() int uses alloc io mem net sync:
 mode=arg(1)
 if mode in "idle-ready","idle-expiry","idle-early","idle-early-expiry","idle-late","idle-signal": return idle_case(mode)?
 if mode in "upload-live","upload-early","upload-early-expiry": return upload_case(mode)?
 use ln=net.listen("127.0.0.1",0)?
 tx=net.connect("127.0.0.1",ln.port()?)?
 rx=ln.accept()?
 if mode=="live": return live_case(&rx,&tx)?
 if mode in "read-ready","read-expiry","read-early","read-early-expiry","read-late":
  return read_case(&rx,&tx,mode)?
 write_case(&tx,&rx,mode)?
"""


def h2_frame(wire):
    header = wire.read(9)
    if len(header) != 9:
        raise AssertionError(f"short HTTP/2 frame header {header!r}")
    size = int.from_bytes(header[:3], "big")
    return (header[3], header[4], int.from_bytes(header[5:], "big"), wire.read(size))


def serve_upload(listener, output, expires):
    # Match the test client before reading a preface. Another local peer can connect first.
    line = output.readline(7)
    port = int(line)
    if not 1 <= port <= 65535 or line != f"{port}\n".encode():
        raise AssertionError("invalid HTTP/2 test client port")
    end = time.monotonic() + 6
    while (remaining := end - time.monotonic()) > 0:
        listener.settimeout(remaining)
        conn, peer = listener.accept()
        if peer == ("127.0.0.1", port):
            break
        conn.close()
    else:
        raise TimeoutError("missing HTTP/2 test client")
    with conn, conn.makefile("rb") as wire:
        conn.settimeout(6)
        if wire.read(24) != b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n":
            raise AssertionError("invalid HTTP/2 client preface")
        conn.sendall(bytes.fromhex("000000040000000000"))
        if h2_frame(wire)[:3] != (4, 0, 0):
            raise AssertionError("missing HTTP/2 client SETTINGS")
        opening = {h2_frame(wire)[:3], h2_frame(wire)[:3]}
        if opening != {(1, 4, 1), (4, 1, 0)}:
            raise AssertionError(f"unexpected HTTP/2 opening frames {opening}")
        if expires:
            if wire.read(1):
                raise AssertionError("expired upload sent DATA")
        else:
            if h2_frame(wire) != (0, 1, 1, b"upload"):
                raise AssertionError("missing complete HTTP/2 upload")
            conn.sendall(bytes.fromhex("00000101050000000188"))


def run_case(command, mode, settings):
    options = dict(cwd=ROOT, env=settings, stderr=subprocess.PIPE, timeout=10)
    if not mode.startswith("upload-"):
        return subprocess.run([*command, mode], stdout=subprocess.PIPE, **options)
    with socket.create_server(("127.0.0.1", 0)) as listener, ThreadPoolExecutor(1) as worker:
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb") as output:
            with os.fdopen(write_fd, "wb") as announce:
                peer = worker.submit(serve_upload, listener, output, mode.endswith("-expiry"))
                result = subprocess.run([*command, mode, str(listener.getsockname()[1])], stdout=announce, **options)
            if (error := peer.exception()) is not None:
                raise AssertionError((mode, result)) from error
            result.stdout = output.read()
            return result


def check(command, preload, first_window):
    modes = [f"{direction}-{finish}" for direction in ("read", "write", "idle")
             for finish in ("ready", "expiry", "early", "early-expiry", "late")]
    modes.extend(("write-peer-eof", "write-retry", "write-error", "write-fast"))
    for mode in [*modes, "upload-early", "upload-early-expiry"]:
        settings = {
            "QQ_STD": str(ROOT / "std"),
            "LD_PRELOAD": str(preload),
            "QQ_TCP_WINDOW_CASE": mode,
        }
        result = run_case(command, mode, settings)
        if "-early" in mode:
            windows = (7, 7, 5)
        elif mode == "idle-late":
            windows = (7,)
        elif mode == "write-retry":
            windows = (first_window, 5000, 4999)
        elif mode == "write-fast":
            windows = ()
        else:
            windows = (first_window, 5000)
        expected = "".join(f"tcp deadline poll {ms}\n" for ms in windows).encode()
        if (result.returncode, result.stdout, result.stderr) != (0, b"", expected):
            raise AssertionError((mode, result))


def check_live(command):
    for mode in ("live", "idle-ready", "upload-live"):
        result = run_case(command, mode, {"QQ_STD": str(ROOT / "std")})
        if (result.returncode, result.stdout, result.stderr) != (0, b"", b""):
            raise AssertionError((mode, result))


def check_signal(command):
    # The child has installed its handler before announcing that it is ready.
    with subprocess.Popen(
        [*command, "idle-signal"], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as child:
        try:
            if not select([child.stdout], [], [], 5)[0] or child.stdout.readline() != b"ready\n":
                raise AssertionError("HTTP idle signal fixture did not start")
            child.send_signal(signal.SIGTERM)
            stdout, stderr = child.communicate(timeout=5)
            if (child.returncode, stdout, stderr) != (0, b"", b""):
                raise AssertionError((child.returncode, stdout, stderr))
        finally:
            if child.poll() is None:
                child.kill()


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
            command = [compiler, "run", "--release", "-t", "interp", source, "--"]
            if _static_elf(compiler):
                check_live(command)
                print(f"PASS {compiler.name} static interpreter with live TCP and HTTP deadlines")
            else:
                check(command, preload, 10000)
            executable = scratch / f"tcp-{compiler.name}"
            subprocess.run(
                [compiler, "build", "--release", "-t", "native", "-o", executable, source],
                cwd=ROOT, env={"QQ_STD": str(ROOT / "std"), "PATH": os.environ.get("PATH", os.defpath)},
                check=True, timeout=30,
            )
            check([executable], preload, 15000)
            check_signal([executable])
            print(f"PASS {compiler.name} TCP and HTTP deadlines plus native signal wake")


if __name__ == "__main__":
    main()
