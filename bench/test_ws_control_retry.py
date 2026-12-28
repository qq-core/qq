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
import std/ed25519
import std/net
import std/str
import std/tls_io
import std/tls13
import std/tls_net
import std/ws
import std/ws_io
import std/ws_session as sessions

const _SHORT=1_000_005_000_000
const _LONG=1_001_000_000_000

struct Side: conn net.TcpStream,session sessions.Session,reader ws_io.Reader

Side.hold(ping str)!net uses alloc io net panic:
 reader.prime(ping) !_: trap()
 assert(sys_clock_ms(true)==1)
 expired=false
 _=reader.read_tcp(&session,&conn,_SHORT) !timeout {expired=true;sessions.Event{}} !_: trap()
 assert(expired&&session.pending().len!=0)
 conn.set_nonblock(true)?

Side.next(op byte,body str) bool uses alloc io panic:
 step,next=reader.poll_tcp(&session,&conn,_LONG) !_: trap()
 event=next else return false
 assert(step.state==async.READY&&event.opcode==op&&event.payload.as_str()==body)
 assert((session.pending().len==0)==(op==ws.OP_PONG))
 true

_duplex(left,right net.TcpStream) int!net uses alloc io net panic:
 a=Side{conn=left session=sessions.session(ws.ROLE_CLIENT) !_: trap()}
 b=Side{conn=right session=sessions.session(ws.ROLE_SERVER) !_: trap()}
 // Both sockets hold a text frame behind the ping read during the upgrade.
 _=a.conn.write_str("\x81\x81\x00\x00\x00\x00x")?
 _=b.conn.write_str("\x81\x01y")?
 a.hold("\x89\x01b")?
 b.hold("\x89\x81\x00\x00\x00\x00a")?
 // Refuse each write until both pings and the following text have surfaced.
 if !a.next(ws.OP_PING,"b"): return 49
 assert(sys_clock_ms(true)==1&&b.next(ws.OP_PING,"a"))
 assert(sys_clock_ms(true)==1&&a.next(ws.OP_TEXT,"y"))
 assert(sys_clock_ms(true)==1&&b.next(ws.OP_TEXT,"x"))
 ws_io.flush_tcp(&a.session,&a.conn,_LONG) !_: trap()
 ws_io.flush_tcp(&b.session,&b.conn,_LONG) !_: trap()
 assert(a.conn.poll_read(1000)&&b.conn.poll_read(1000))
 assert(a.next(ws.OP_PONG,"a")&&b.next(ws.OP_PONG,"b"))
 assert(!a.conn.poll_read(0)&&!b.conn.poll_read(0))
 0

const _PEER_CLOSE="\x88\x82\x00\x00\x00\x00\x03\xe8"
const _PONG_CLOSE="\x8a\x01q\x88\x02\x03\xe8"

struct _Control: seen uint,done bool

_Control.note(step async.Step,next ?sessions.Event) uses alloc panic:
 if event=next:
  if seen==0: assert(event.opcode==ws.OP_PING&&event.payload.as_str()=="q")
  else: assert(seen==1&&event.close_code()==1000)
  seen++
 done=step.state==async.DONE

type _TlsOpen=net|eof|badtls|badrec|badtag|badcert|badfin|badlen|seqovf|rand
_tls_pair(left,right net.TcpStream) (tls_net.TlsStream,tls_net.TlsStream)!_TlsOpen uses alloc io net:
 seed byte[32];pk byte[32];ed25519.pk_from_seed(seed[..],pk[..])?
 ch=tls_net.client_start(&left,"localhost",tls13.GROUP_X25519)?
 sh=tls_net.server_start(&right,seed[..] as str,pk[..] as str,tls13.GROUP_X25519)?
 (tls_net.client_finish(left,&ch,pk[..] as str)?,tls_net.server_finish(right,&sh)?)

_pong_close(left,right net.TcpStream,tls bool) int!net|eof uses alloc io net panic:
 order _Control
 if tls:
  client,server=_tls_pair(left,right) !_: trap()
  use session=sessions.session(ws.ROLE_SERVER) !_: trap()
  reader ws_io.Reader
  // Leave a complete ping buffered behind an empty text frame from the peer.
  client.write_all("\x81\x80\x00\x00\x00\x00\x89\x81\x00\x00\x00\x00q") !_: trap()
  ready=reader.read_tls(&session,&server,net.deadline_after(2000)?) !_: trap()
  assert(ready.opcode==ws.OP_TEXT&&ready.payload.len==0&&reader.buffered()==7)
  assert(sys_clock_ms(true)==1)
  expired=false
  _=reader.read_tls(&session,&server,_SHORT) !timeout {expired=true;sessions.Event{}} !_: trap()
  assert(expired&&session.pending()=="\x8a\x01q")
  session.send_text("later") !_: trap()
  client.write_all_deadline(_PEER_CLOSE,_LONG) !_: trap()
  use stream=tls_io.stream(server) !_: trap()
  assert(sys_clock_ms(true)==1)
  for i..12:
   step,next=reader.poll_tls(&session,&stream,_LONG) !_: trap()
   if i<2: assert(stream.pending()==24)
   order.note(step,next)
   if order.done: break
  assert(order.done&&order.seen==2&&session.finished()&&stream.pending()==0)
  use wire=str.buf_new()
  while wire.len<_PONG_CLOSE.len:
   n=client.read_record_deadline(&wire,_LONG) !_: trap()
   assert(n!=0)
  ready_rx=client.read_ready() !_: trap()
  return if wire.as_str()==_PONG_CLOSE&&!ready_rx: 0 else: 61
 side=Side{conn=right session=sessions.session(ws.ROLE_SERVER) !_: trap()}
 side.hold("\x89\x81\x00\x00\x00\x00q")?
 side.session.send_text("later") !_: trap()
 assert(left.write_str_deadline(_PEER_CLOSE,_LONG)?==_PEER_CLOSE.len&&sys_clock_ms(true)==1)
 for i..8:
  step,next=side.reader.poll_tcp(&side.session,&side.conn,_LONG) !_: trap()
  if i<2: assert(side.session.pending()=="\x01q")
  order.note(step,next)
  if order.done: break
 assert(order.done&&order.seen==2&&side.session.finished())
 wire byte[7]
 left.read_exact_deadline(wire[..],_LONG)?
 if wire[..] as str==_PONG_CLOSE&&!left.poll_read(0): 0 else: 62

main() int uses alloc io net panic:
 use ln=net.listen("127.0.0.1",0)?
 left=net.connect("127.0.0.1",ln.port()?)?
 right=ln.accept()?
 if arg(1) in "tcp_pong_close","tls_pong_close": return _pong_close(left,right,arg(1)=="tls_pong_close")?
 use session=sessions.session(ws.ROLE_SERVER)?
 reader ws_io.Reader
 mode=arg(1)
 if mode=="duplex": return _duplex(left,right)?
 if mode in "tls","poll","tls_ping","tls_wait":
  client,server=_tls_pair(left,right)?
  is_ping=mode in "tls_ping","tls_wait"
  reader.prime(if is_ping: "\x89\x81\x00\x00\x00\x00q" else: "\x88\x85\x00\x00\x00\x00\x03\xe9bye")?
  assert(sys_clock_ms(true)==1)
  expired=false
  _=reader.read_tls(&session,&server,_SHORT) !timeout {expired=true;sessions.Event{}} !_: trap()
  assert(expired&&session.closing()!=is_ping&&!session.finished()&&reader.tls_read_ready(&server)?)
  if is_ping: session.send_text("later")?
  if mode in "poll","tls_wait":
   use stream=tls_io.stream(server)?
   // Hold the reply in TLS after the session accepts the control frame.
   assert(sys_clock_ms(true)==1)
   step,early=reader.poll_tls(&session,&stream,_LONG)?
   assert(session.finished()!=is_ping&&stream.pending()>0)
   if is_ping:
    held=early else return 48
    assert(step.state==async.READY&&held.opcode==ws.OP_PING&&held.payload.as_str()=="q")
    pending,again=reader.poll_tls(&session,&stream,_LONG)?
    assert(again==none&&stream.pending()==0&&session.pending()=="\x81\x05later")
    assert(pending.events&net.POLL_OUT!=0)
    return 0
   assert(early==none)
   assert(step.state==async.PENDING_IO_TIMER&&step.events==net.POLL_OUT&&step.wake_ns==_LONG)
   ready,next=reader.poll_tls(&session,&stream,_LONG)?
   event=next else return 42
   assert(ready.state==async.READY&&stream.pending()==0)
   assert(event.close_code()==1001)
   done,last=reader.poll_tls(&session,&stream,_LONG)?
   assert(done.state==async.DONE&&last==none)
   return 0
  ev=reader.read_tls(&session,&server,_LONG)?
  if is_ping:
   assert(ev.opcode==ws.OP_PING&&session.pending()=="\x81\x05later")
   return 0
  assert(ev.close_code()==1001&&ev.payload.as_str()[2..]=="bye"&&session.finished())
  _=reader.read_tls(&session,&server,_LONG) !closed: return 0
  return 41
 reader.prime("\x89\x81\x00\x00\x00\x00q\x81\x81\x00\x00\x00\x00z")?
 assert(sys_clock_ms(true)==1)
 for i..2:
  expired=false
  _=reader.read_tcp(&session,&right,_SHORT) !timeout {expired=true;sessions.Event{}} !_: trap()
  assert(expired&&reader.buffered()==7&&session.pending()=="\x8a\x01q")
 if mode!="tcp":
  // A later application frame must not delay the ping once its pong is on the wire.
  if mode=="drained": ws_io.flush_tcp(&session,&right,_LONG)?
  session.send_text("later")?
  if mode=="tcp_ping":
   event=reader.read_tcp(&session,&right,_LONG)?
   assert(event.opcode==ws.OP_PING)
  else:
   right.set_nonblock(true)?
   step,next=reader.poll_tcp(&session,&right,_LONG)?
   held=next else return 44
   assert(step.state==async.READY&&held.opcode==ws.OP_PING)
  assert(session.pending()=="\x81\x05later"&&reader.buffered()==7)
  return 0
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
            subprocess.run([args.cc, "-std=c11", "-O0", "-pthread", generated,
                            ROOT / "bench/fixtures/ws_control_clock.c",
                            "-Wl,--wrap=clock_gettime,--wrap=send,--wrap=write", "-o", binary], check=True, timeout=120)
            for mode in ("tcp", "tls", "poll", "tcp_ping", "tcp_wait", "drained", "duplex",
                         "tls_ping", "tls_wait"):
                subprocess.run([binary, mode], timeout=15, check=True)
            for mode in ("tcp_pong_close", "tls_pong_close"):
                subprocess.run([binary, mode], env=dict(os.environ, QQ_WS_PARTIAL_PONG="1"),
                               timeout=15, check=True)
            print(f"PASS {compiler} WebSocket ping and close survive a timed-out reply")


if __name__ == "__main__":
    main()
