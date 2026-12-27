#!/usr/bin/env python3
"""Check completed HTTP/2 responses and reuse after local socket errors."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = r"""import std/h2
import std/hpack
import std/net
import std/str

late_write(cfg *h2.H2Config,client *h2.H2Conn,server *net.TcpStream,mode str) int uses alloc io net mem:
 tunnel=mode in "late_ping_tunnel","late_upload_tunnel"
 active=mode in "late_ping_active","late_upload_active"
 ping=str.starts_with(mode,"late_ping")
 upload=str.starts_with(mode,"late_upload")
 request=if tunnel: h2.request("CONNECT","one.test:443","","") else: h2.request("POST","one.test","http","/")
 request.set_body("upload")
 hdr=str.buf_new()
 hpack.enc_indexed(&hdr,8)
 if mode=="late_ping_length": hpack.enc_header(&hdr,"content-length","1",false)
 wire=str.buf_new()
 h2.encode_frame(&wire,h2.FT_SETTINGS,0,0,if upload: "" else: "\x00\x04\x00\x00\x00\x00")?
 h2.encode_frame(&wire,h2.FT_HEADERS,h2.FL_END_HEADERS|(if active: 0 else: h2.FL_END_STREAM),1,hdr.as_str())?
 if ping: h2.encode_frame(&wire,h2.FT_PING,0,0,"afterend")?
 elif !upload: h2.encode_frame(&wire,h2.FT_SETTINGS,0,0,"")?
 _=server.write_str_timeout(wire.as_str(),2000)?
 if !client.c.poll_read(2000): return 30
 response=client.send_timeout(cfg,&request,0,2000) !net {
  if client.dead&&!client.c.open: return 10
  return 31
 } !badh2 {
  if client.dead&&!client.c.open: return 11
  return 32
 }
 if response.status!=200||response.body.len!=0: return 33
 if mode=="late_upload_healthy":
  if client.dead||!client.c.open||client.c.nonblock: return 34
  dl=net.deadline_after(2000)?
  preface byte[24]
  server.read_exact_deadline(preface[..],dl)?
  first=h2.read_frame_deadline(server,16384,dl)?
  head=h2.read_frame_deadline(server,16384,dl)?
  ack=h2.read_frame_deadline(server,16384,dl)?
  if head.ftype==h2.FT_SETTINGS: head,ack=(ack,head)
  if first.ftype!=h2.FT_SETTINGS||first.flags!=0||first.sid!=0: return 40
  if head.ftype!=h2.FT_HEADERS||head.sid!=1: return 40
  if ack.ftype!=h2.FT_SETTINGS||ack.flags!=h2.FL_ACK||ack.sid!=0||ack.payload.len!=0: return 40
  data=h2.read_frame_deadline(server,16384,dl)?
  if data.ftype!=h2.FT_DATA||data.flags!=h2.FL_END_STREAM||data.sid!=1||data.payload!="upload": return 41
 elif !client.dead||client.c.open: return 35
 0

main() int uses alloc io net mem:
 mode=arg(1)
 cfg=h2.default_config()
 cfg.clear_settings()
 cfg.set_window_update(0)
 cfg.add_setting(4,8)
 use listener=net.listen("127.0.0.1",0)?
 use client=h2.connect_h2c_timeout("127.0.0.1",listener.port()?,&cfg,2000)?
 use server=listener.accept()?
 if str.starts_with(mode,"late_"): return late_write(&cfg,&client,&server,mode)?
 post=mode=="cancel"
 tunnel=mode in "tunnel","restore_tunnel"
 hdr=str.buf_new()
 hpack.enc_indexed(&hdr,8)
 if mode in "credit","length","healthy":
  hpack.enc_header(&hdr,"content-length",if mode=="length": "5" else: "4",false)
 wire=str.buf_new()
 h2.encode_frame(&wire,h2.FT_SETTINGS,0,0,"\x00\x04\x00\x00\x00\x00")?
 h2.encode_frame(&wire,h2.FT_HEADERS,h2.FL_END_HEADERS|(if post: h2.FL_END_STREAM else: 0),1,hdr.as_str())?
 if !post: h2.encode_frame(&wire,h2.FT_DATA,if mode=="active": 0 else: h2.FL_END_STREAM,1,"done")?
 _=server.write_str_timeout(wire.as_str(),2000)?
 if !client.c.poll_read(2000): return 30
 req=if tunnel: h2.request("CONNECT","one.test:443","","") elif post: h2.request("POST","one.test","http","/") else: h2.request("GET","one.test","http","/")
 if post||mode=="tunnel": req.set_body("upload")
 r=client.send_timeout(&cfg,&req,4,2000) !net {
  if client.dead&&!client.c.open: return 10
  return 31
 } !badh2 {
  if client.dead: return 11
  return 32
 }
 if r.status!=200||r.body.as_str()!=(if post: "" else: "done"): return 33
 if mode in "healthy","limit_healthy","restore_limit":
  if client.dead||!client.c.open||client.c.nonblock: return 34
 elif !client.dead||client.c.open: return 35
 if mode in "limit_healthy","restore_limit":
  h2.write_frame(&server,h2.FT_SETTINGS,0,0,"\x00\x06\x00\x00\x00\x00")?
  if !client.c.poll_read(2000): return 36
  refused=false
  _=client.send_timeout(&cfg,&req,4,2000) !limit {refused=true;h2.H2Resp{}}
  if !refused||client.next_sid!=3: return 37
  if mode=="restore_limit":
   if !client.dead||client.c.open: return 38
  elif client.dead||!client.c.open||client.c.nonblock: return 39
 0
"""

CASES = (
    ("healthy", "", 0),
    ("credit", "credit", 0),
    ("cancel", "cancel", 0),
    ("active", "credit", 10),
    ("tunnel", "credit", 10),
    ("length", "credit", 11),
    ("restore", "restore", 0),
    ("restore_tunnel", "restore", 10),
    ("limit_healthy", "", 0),
    ("restore_limit", "restore_limit", 0),
    ("late_ping", "ping", 0),
    ("late_settings", "settings", 0),
    ("late_upload", "upload", 0),
    ("late_ping_active", "ping", 10),
    ("late_upload_active", "upload", 10),
    ("late_ping_tunnel", "ping", 10),
    ("late_upload_tunnel", "upload", 10),
    ("late_ping_length", "ping", 11),
    ("late_upload_healthy", "", 0),
)
WRITE_FAILURE = b"injected H2 write failure\n"
FAULT = {
    "": b"",
    "credit": WRITE_FAILURE,
    "cancel": WRITE_FAILURE,
    "ping": WRITE_FAILURE,
    "settings": WRITE_FAILURE,
    "upload": WRITE_FAILURE,
    "restore": b"injected H2 mode restoration failure\n",
    "restore_limit": b"injected H2 mode restoration failure\n",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--cc", default="cc")
    args = parser.parse_args()
    if sys.platform != "linux":
        print("SKIP HTTP/2 socket interposition requires Linux")
        return

    with TemporaryDirectory(prefix="qq_h2_response_") as folder:
        work = Path(folder)
        source, binary, shim = work / "response.qq", work / "response", work / "io_fault.so"
        source.write_text(PROGRAM)
        fixture = ROOT / "bench/fixtures/h2_response_shutdown.c"
        subprocess.run(
            [args.cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-fPIC", "-shared",
             fixture, "-o", shim, "-ldl"],
            check=True, timeout=30,
        )
        settings = {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C", "QQ_STD": str(args.std.resolve())}
        subprocess.run(
            [args.qq.resolve(), "build", "--release", "-t", "native", "-o", binary, source],
            env=settings, check=True, timeout=90,
        )
        failures = []
        for mode, fault, code in CASES:
            result = subprocess.run(
                [binary, mode], env=settings | {"LD_PRELOAD": str(shim), "QQ_H2_COMPLETION_FAULT": fault},
                capture_output=True, timeout=8,
            )
            if (result.returncode, result.stdout, result.stderr) != (code, b"", FAULT[fault]):
                failures.append((mode, result.returncode, result.stdout, result.stderr))
        if failures:
            raise AssertionError(f"HTTP/2 response completion cases failed {failures}")
    print(f"PASS {len(CASES)} HTTP/2 response completion cases")


if __name__ == "__main__":
    main()
