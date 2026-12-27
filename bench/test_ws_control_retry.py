#!/usr/bin/env python3
"""Check that a timed-out control reply preserves the decoded WebSocket event."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]

PROGRAM = r"""import std/async
import std/net
import std/tls_io
import std/tls13
import std/tls_net
import std/ws
import std/ws_io
import std/ws_session as sessions

const _SHORT=1_000_005_000_000
const _LONG=1_001_000_000_000

main() int uses alloc io net panic:
 use ln=net.listen("127.0.0.1",0)?
 left=net.connect("127.0.0.1",ln.port()?)?
 right=ln.accept()?
 use session=sessions.session(ws.ROLE_SERVER)?
 reader ws_io.Reader
 if arg(1)!="tcp":
  ch=tls_net.client_start(&left,"localhost",tls13.GROUP_X25519)?
  sh=tls_net.server_start(&right,"","",tls13.GROUP_X25519)?
  use client=tls_net.client_finish(left,&ch,"")?
  server=tls_net.server_finish(right,&sh)?
  reader.prime("\x88\x85\x00\x00\x00\x00\x03\xe9bye")?
  assert(sys_clock_ms(true)==1)
  expired=false
  _=reader.read_tls(&session,&server,_SHORT) !timeout {expired=true;sessions.Event{}} !_: trap()
  assert(expired&&session.closing()&&!session.finished()&&reader.tls_read_ready(&server)?)
  if arg(1)=="poll":
   use stream=tls_io.stream(server)?
   // Hold the reply in TLS after the session has accepted every close byte.
   assert(sys_clock_ms(true)==1)
   step,early=reader.poll_tls(&session,&stream,_LONG)?
   assert(session.finished()&&stream.pending()>0&&early==none)
   assert(step.state==async.PENDING_IO_TIMER&&step.events==net.POLL_OUT&&step.wake_ns==_LONG)
   ready,next=reader.poll_tls(&session,&stream,_LONG)?
   close=next else return 42
   assert(ready.state==async.READY&&stream.pending()==0&&close.close_code()==1001)
   done,last=reader.poll_tls(&session,&stream,_LONG)?
   assert(done.state==async.DONE&&last==none)
   return 0
  ev=reader.read_tls(&session,&server,_LONG)?
  assert(ev.close_code()==1001&&ev.payload.as_str()[2..]=="bye"&&session.finished())
  _=reader.read_tls(&session,&server,_LONG) !closed: return 0
  return 41
 reader.prime("\x89\x81\x00\x00\x00\x00q\x81\x81\x00\x00\x00\x00z")?
 assert(sys_clock_ms(true)==1)
 for i..2:
  expired=false
  _=reader.read_tcp(&session,&right,_SHORT) !timeout {expired=true;sessions.Event{}} !_: trap()
  assert(expired&&reader.buffered()==7&&session.pending()=="\x8a\x01q")
 ping=reader.read_tcp(&session,&right,_LONG)?
 assert(ping.opcode==ws.OP_PING&&ping.payload.as_str()=="q")
 msg=reader.read_tcp(&session,&right,_LONG)?
 assert(msg.opcode==ws.OP_TEXT&&msg.payload.as_str()=="z")
 wire byte[3]
 left.read_exact_deadline(wire[..],_LONG)?
 assert(wire[..] as str=="\x8a\x01q"&&!left.poll_read(0))
 0
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--cc", default="clang")
    args = parser.parse_args()
    if sys.platform != "linux":
        print("SKIP control reply clock interposition requires Linux")
        return
    with tempfile.TemporaryDirectory(prefix="qq_ws_control_") as directory:
        source = Path(directory) / "control.qq"
        source.write_text(PROGRAM)
        generated, binary = source.with_suffix(".c"), source.with_suffix("")
        for compiler in (args.qq, args.qqc):
            subprocess.run([compiler, "build", "--release", "-t", "c11", "-o", generated, source],
                           env=dict(os.environ, QQ_STD=str(ROOT / "std")), check=True, timeout=120)
            subprocess.run([args.cc, "-std=c11", "-O0", "-pthread", generated, ROOT / "bench/fixtures/ws_control_clock.c",
                            "-Wl,--wrap=clock_gettime,--wrap=send", "-o", binary], check=True, timeout=120)
            for mode in ("tcp", "tls", "poll"):
                subprocess.run([binary, mode], timeout=15, check=True)
            print(f"PASS {compiler} WebSocket ping and close survive a timed-out reply")


if __name__ == "__main__":
    main()
