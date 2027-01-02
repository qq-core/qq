#!/usr/bin/env python3
"""Check TLS 1.3 record compatibility and shutdown on loopback."""

import argparse
import os
from pathlib import Path
import queue
import socket
import subprocess
import tempfile
import threading

from test_tls_webpki import build_fixture as build, certificates, server_context

ROOT = Path(__file__).resolve().parents[1]
CCS = b"\x14\x03\x03\x00\x01\x01"
WARNING = b"\x15\x03\x03\x00\x02\x01\x5a"
HRR_RANDOM = bytes.fromhex("cf21ad74e59a6111be1d8c021e65b891c2a211167abb8c5e079e09e2c8a8339c")
HANDSHAKE = 22
CIPHERTEXT = 23
BAD_HANDSHAKE_RECORD = 41
BAD_APPLICATION_RECORD = 42
BAD_RETRY = 43

CLIENT = r'''
import std/ed25519
import std/fs
import std/net
import std/os
import std/str
import std/time
import std/tls13
import std/tls_net

main() int uses io alloc net:
 port=str.parse_u64(os.argv(1))?; ca=os.argv(2)
 stream=if ca.len==0:
  seed byte[32];pk byte[32];ed25519.pk_from_seed(seed[..],pk[..])?
  tls_net.dial_x25519_timeout("127.0.0.1",port,pk[..] as str,"localhost",5000) !badrec: return 41
 elif os.argc()==4&&os.argv(3)=="split":
  use roots=fs.read_limit(ca,32768)?
  conn=net.connect_timeout("127.0.0.1",port,5000)?
  use hs=tls_net.client_start_timeout(&conn,"localhost",tls13.GROUP_X25519,5000)?
  now=time.unix_ms()?
  tls_net.client_finish_webpki(conn,&hs,"localhost",(now/1000) as int,roots.as_str()) !badtls: return 43
 else:
  tls_net.dial_webpki_timeout("localhost",port,ca,5000,"127.0.0.1") !badrec {return 41} !badtls {return 43}
 stream.write_all_timeout("hi",5000)?
 buf byte[2]; n=stream.read_timeout(buf[..],5000) !badrec: return 42
 if n!=2||buf[..] as str!="ok": return 1
 stream.shutdown()
 0
'''

HANDOFF = r'''
import std/net
import std/os
import std/str
import std/tls_io
import std/tls_net

_wait(s *tls_io.Stream,end uint)!net uses alloc io net sync:
 use p=net.poller()
 p.add(s.fd(),s.interests(s.pending()==0))
 ms=net.deadline_remaining(end)
 ms>0&&p.wait(ms)?==1 else net

_read_piece(s *tls_io.Stream,pos uint) uint!tls_io.ReadErr|mismatch uses alloc io:
 buf byte[4093]
 n=s.try_read_into(buf[..])?
 pos+n<=16385 else mismatch
 for i..n: buf[i]==((pos+i)%251) as byte else mismatch
 n

main() int uses alloc io net sync:
 port=str.parse_u64(os.argv(1))?
 link=tls_net.dial_webpki_timeout("localhost",port,os.argv(2),5000,"127.0.0.1")?
 end=net.deadline_after(5000)?
 lead byte[1]
 if link.read_deadline(lead[..],end)?!=1||lead[0]!='s': return 1
 // The peer waits for shutdown. Only the buffered plaintext is ready.
 buf byte[3]
 if !link.read_ready()?||link.read_deadline(buf[..1],0)?!=1: return 8
 use s=tls_io.stream(link)?
 if s.buffered()!=2: return 2
 // Close the write side while the rest of the first record is still buffered.
 while true:
  s.try_shutdown() !wouldblock {_wait(&s,end)?;continue}
  break
 if s.pending()!=0||s.buffered()!=2||s.interests(true,true)!=net.POLL_IN: return 3
 if s.try_read_into(buf[1..])?!=2||buf[..] as str!="eed": return 4
 pos=0
 while true:
  n=_read_piece(&s,pos) !wouldblock {_wait(&s,end)?;continue} !mismatch: return 5
  if n==0: break
  pos+=n
 if pos!=16385||!s.eof()||s.interests(true,true)!=0||s.pending()!=0: return 6
 if _read_piece(&s,pos)?!=0: return 7
 0
'''

SERVER = r'''
import std/ed25519
import std/io
import std/net
import std/str
import std/tls_net

main() int uses io alloc net:
 listener=net.listen("127.0.0.1",0)?
 port=str.buf_new(); port.push_u64(listener.port()?); io.println(port.as_str())
 conn=listener.accept()?
 seed byte[32];pk byte[32];ed25519.pk_from_seed(seed[..],pk[..])?
 stream=tls_net.accept_x25519_timeout(conn,seed[..] as str,pk[..] as str,5000) !badrec: return 41
 buf byte[2]
 if stream.read_timeout(buf[..],5000)?!=2||buf[..] as str!="hi": return 1
 stream.write_all_timeout("ok",5000)?
 if stream.read_timeout(buf[..],5000)?==0: 0 else: 2
'''


def receive_exact(sock, size):
    data = bytearray()
    while len(data) < size:
        part = sock.recv(size - len(data))
        if not part:
            if not data:
                return None
            raise ConnectionError("short TLS record")
        data.extend(part)
    return bytes(data)


def receive_record(sock):
    header = receive_exact(sock, 5)
    if header is None:
        return None
    payload = receive_exact(sock, int.from_bytes(header[3:5], "big"))
    if payload is None:
        raise ConnectionError("missing TLS record payload")
    return header + payload


def hello_session_id(record, message_type):
    if len(record) < 44 or record[5] != message_type:
        return None
    length = record[43]
    end = 44 + length
    return record[44:end] if length <= 32 and end <= len(record) else None


def fragment(record, body):
    return record[:3] + len(body).to_bytes(2, "big") + body


class RecordProxy:
    def __init__(self, port, transform=None):
        self.port = port
        self.transform = transform
        self.client_records = []
        self.server_records = []
        self.order = []
        self.errors = []
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.listener.settimeout(8)
        self.front = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, kind, value, traceback):
        self.thread.join(10)
        self.listener.close()
        if self.thread.is_alive():
            raise TimeoutError("TLS record proxy did not stop")

    def serve(self):
        try:
            client, _ = self.listener.accept()
            with client, socket.create_connection(("127.0.0.1", self.port), timeout=8) as peer:
                client.settimeout(8)
                sender = threading.Thread(target=self.pump, args=(client, peer, self.client_records), daemon=True)
                sender.start()
                self.pump(peer, client, self.server_records, self.transform)
                sender.join(8)
                if sender.is_alive():
                    self.errors.append("client record forwarding did not stop")
        except OSError as error:
            self.errors.append(str(error))

    def pump(self, src, dst, trace, transform=None):
        try:
            while (record := receive_record(src)) is not None:
                trace.append(record)
                outgoing = transform(record) if transform else record
                self.order.append((trace is self.server_records, record[0]))
                dst.sendall(outgoing)
        except (OSError, AssertionError) as error:
            self.errors.append(str(error))
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass


def transform_record(*, version=None, ccs_version=None, ciphertext_version=None,
                     before=b"", after=0, body=b"\x01", split=None):
    applied = []
    initial = True

    def transform(record):
        nonlocal initial
        if ciphertext_version is not None and record[0] == CIPHERTEXT:
            applied.append("ciphertext version")
            return record[:1] + ciphertext_version.to_bytes(2, "big") + record[3:]
        if record[0] != HANDSHAKE:
            return record
        if version is not None:
            applied.append("handshake version")
            record = record[:1] + version.to_bytes(2, "big") + record[3:]
        if not initial:
            return record
        initial = False
        ccs = CCS if ccs_version is None else CCS[:1] + ccs_version.to_bytes(2, "big") + CCS[3:]
        if before or after:
            applied.append("inserted plaintext controls")
            return before + record + fragment(ccs, body) * after
        if split is not None:
            handshake = record[5:]
            mid = len(handshake) // 2
            if not mid:
                raise AssertionError("peer ServerHello was already split")
            applied.append("split ServerHello")
            return fragment(record, handshake[:mid]) + (CCS if split else b"") + fragment(record, handshake[mid:])
        return record

    return transform, applied


def assert_flight(trace, prefix):
    types = [record[0] for record in trace]
    if types[:len(prefix)] != prefix or len([record for record in trace if record[0] == 20]) != 1:
        raise AssertionError(f"expected one CCS in {prefix!r}, observed {types!r}")
    if trace[prefix.index(20)] != CCS:
        raise AssertionError("compatibility CCS was not encoded as TLS 1.3 plaintext")


def assert_client_flight(proxy, retry=False):
    assert_flight(proxy.client_records, [22, 20, 22, 23] if retry else [22, 20, 23])
    if retry:
        if proxy.server_records[0][11:43] != HRR_RANDOM or proxy.client_records[2][5] != 1:
            raise AssertionError("expected HelloRetryRequest followed by a second ClientHello")
    expected_server_type = HANDSHAKE if retry else CIPHERTEXT
    if proxy.order.index((False, 20)) < proxy.order.index((True, expected_server_type)):
        raise AssertionError("client emitted CCS before the server flight")


def run_openssl(client, cwd, label, expected=0, group="", late=False, handoff=False,
                leaf="rsa-leaf", split_api=False, **changes):
    context = server_context(cwd / leaf)
    if group:
        context.set_ecdh_curve(group)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(8)
    failures, completed = [], []

    def serve():
        with listener:
            try:
                raw, _ = listener.accept()
                with raw:
                    raw.settimeout(8)
                    with context.wrap_socket(raw, server_side=True, suppress_ragged_eofs=False) as peer:
                        if handoff:
                            peer.sendall(b"seed")
                            if peer.recv(1):
                                raise AssertionError("expected a TLS close before the final response")
                            peer.sendall(bytes(i % 251 for i in range(16385)))
                            peer.unwrap().close()
                            completed.append("shutdown")
                            return
                        if late:
                            with socket.socket(fileno=os.dup(peer.fileno())) as unwrapped:
                                unwrapped.sendall(CCS)
                            completed.append("late CCS")
                        if receive_exact(peer, 2) != b"hi":
                            raise AssertionError("peer did not receive the expected application bytes")
                        peer.sendall(b"ok")
                        if peer.recv(1):
                            raise AssertionError("unexpected application data after the exchange")
            except (OSError, AssertionError) as error:
                failures.append(str(error))

    peer = threading.Thread(target=serve, daemon=True)
    transform, applied = transform_record(**changes)
    with RecordProxy(listener.getsockname()[1], transform) as proxy:
        peer.start()
        child = run_client(client, cwd, proxy.front, cwd / "rsa.pem", split_api)
    peer.join(9)
    if peer.is_alive():
        raise TimeoutError(f"{label}: TLS peer did not stop")
    if child.returncode != expected or (not expected and (failures or proxy.errors)):
        raise AssertionError(f"{label}: expected status {expected}, got {child.returncode}. "
                             f"{child.stdout!r} {child.stderr!r}. Peer={failures!r}, proxy={proxy.errors!r}")
    if (changes and not applied) or (late and not completed):
        raise AssertionError(f"{label}: did not exercise the planned record change")
    if handoff and "shutdown" not in completed:
        raise AssertionError(f"{label} did not finish the TLS shutdown exchange")
    if not expected:
        assert_client_flight(proxy, retry=bool(group))
    print(f"{label}: {'accepted' if not expected else 'rejected'}", flush=True)


def run_client(binary, cwd, port, ca="", split_api=False):
    args = [str(binary), str(port), str(ca)]
    if split_api:
        args.append("split")
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=12)


def run_cookie_retry(client, cwd):
    def vector(data, width=2):
        return len(data).to_bytes(width, "big") + data

    # More than 32 incoming fragments and more than one outgoing record.
    cookie = b"\x00\x2c" + vector(vector(bytes(range(251)) * 66))
    extensions = b"\x00\x2b\x00\x02\x03\x04" + cookie
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(8)
        port = str(listener.getsockname()[1])
        child = subprocess.Popen([client, port, cwd / "rsa.pem"], cwd=cwd)
        try:
            raw, _ = listener.accept()
            with raw:
                raw.settimeout(8)
                first = receive_record(raw)
                sid = first and hello_session_id(first, 1)
                if not sid:
                    raise AssertionError("expected a ClientHello with a session ID")
                body = b"\x03\x03" + HRR_RANDOM + vector(sid, 1) + b"\x13\x01\x00" + vector(extensions)
                retry = b"\x02" + vector(body, 3)
                wire = b"".join(fragment(b"\x16\x03\x03", retry[i:i + 512]) for i in range(0, len(retry), 512))
                raw.sendall(wire)
                if receive_record(raw) != CCS:
                    raise AssertionError("expected CCS before the cookie echo")
                hello = first[5:]
                second = bytearray()
                while len(second) < len(hello) + len(cookie):
                    record = receive_record(raw)
                    if not record or record[:3] != b"\x16\x03\x03" or not 0 < len(record) - 5 <= 16384:
                        raise AssertionError("expected a bounded ClientHello fragment")
                    second.extend(record[5:])
                # Only the cookie and the enclosing lengths should change.
                pos = 39 + len(sid)
                pos += 2 + int.from_bytes(hello[pos:pos + 2], "big")
                pos += 1 + hello[pos]
                offered = second[pos + 2:]
                if (second != b"\x01" + vector(hello[4:pos] + vector(offered), 3)
                        or offered.replace(cookie, b"", 1) != hello[pos + 2:]):
                    raise AssertionError("cookie retry changed the rest of the ClientHello")
                raw.sendall(wire)
                if child.wait(timeout=8) != BAD_RETRY:
                    raise AssertionError("expected the client to refuse a second retry")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    print("fragmented cookie echoed and repeated retry rejected", flush=True)


def run_qq_server(server, client, cwd, early=False):
    with subprocess.Popen([str(server)], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
        ports = queue.Queue()
        reader = threading.Thread(target=lambda: ports.put(proc.stdout.readline()), daemon=True)
        reader.start()
        try:
            port = int(ports.get(timeout=8))
            if early:
                with socket.create_connection(("127.0.0.1", port), timeout=8) as raw:
                    raw.sendall(CCS)
                    raw.shutdown(socket.SHUT_WR)
                    record = receive_record(raw)
                    if record is not None and (record[0] != 21 or record[5:] != b"\x02\x0a"):
                        raise AssertionError(f"unexpected record before ClientHello: {record!r}")
            else:
                with RecordProxy(port) as proxy:
                    child = run_client(client, cwd, proxy.front)
                if child.returncode or proxy.errors:
                    raise AssertionError(f"QQ client failed: {child.returncode} {child.stderr!r} {proxy.errors!r}")
                client_id = hello_session_id(proxy.client_records[0], 1)
                server_id = hello_session_id(proxy.server_records[0], 2)
                if not client_id or client_id != server_id:
                    raise AssertionError("QQ ServerHello did not echo a non-empty session ID")
                assert_flight(proxy.server_records, [22, 20, 23])
                assert_client_flight(proxy)
            status = proc.wait(timeout=8)
            if status != (BAD_HANDSHAKE_RECORD if early else 0):
                raise AssertionError(f"QQ server returned {status}: {proc.stderr.read()!r}")
        finally:
            if proc.poll() is None:
                proc.kill()
    print("QQ server rejected CCS before ClientHello" if early else "QQ server sent CCS after ServerHello", flush=True)


def main():
    import ssl

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--target", default="native")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--baseline-std", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="tls-record-compat-") as directory:
        cwd = Path(directory)
        here = Path.cwd()
        try:
            os.chdir(cwd)
            certificates(large=True)
            if len(ssl.PEM_cert_to_DER_cert(Path("large.pem").read_text())) <= 32768:
                raise AssertionError("certificate should exceed two plaintext records")
        finally:
            os.chdir(here)
        client = build("client", CLIENT, args.qq, args.target, args.std, cwd)
        server = build("server", SERVER, args.qq, args.target, args.std, cwd)
        run_openssl(client, cwd, "repeated CCS before initial ServerHello", before=CCS * 2)
        run_openssl(client, cwd, "shared plaintext skip budget at the limit", before=(CCS + WARNING) * 8)
        run_openssl(client, cwd, "shared plaintext skip budget overflow", BAD_HANDSHAKE_RECORD, before=(CCS + WARNING) * 8 + CCS)
        run_openssl(client, cwd, "ignored handshake record version and repeated CCS", version=0x7F01, after=2)
        run_openssl(client, cwd, "HRR with repeated CCS and ignored record version",
                    version=0x7F01, after=2, group="prime256v1")
        run_openssl(client, cwd, "split WebPKI P-256 retry", group="prime256v1", split_api=True)
        run_openssl(client, cwd, "record version 0x0300", version=0x0300)
        run_openssl(client, cwd, "ignored CCS record version", ccs_version=0x7F01, after=1)
        run_openssl(client, cwd, "fragmented ServerHello", split=False)
        run_openssl(client, cwd, "multi-record certificate", leaf="large")
        for body in (b"", b"\x02", b"\x01\x01"):
            run_openssl(client, cwd, f"invalid CCS payload {body.hex()!r}", BAD_HANDSHAKE_RECORD, after=1, body=body)
        run_openssl(client, cwd, "record version 0x02ff", BAD_HANDSHAKE_RECORD, version=0x02FF)
        run_openssl(client, cwd, "CCS version below 0x0300", BAD_HANDSHAKE_RECORD, ccs_version=0x0200, after=1)
        run_openssl(client, cwd, "TLSCiphertext version 0x0304", BAD_HANDSHAKE_RECORD, ciphertext_version=0x0304)
        run_openssl(client, cwd, "CCS inside fragmented ServerHello", BAD_HANDSHAKE_RECORD, split=True)
        run_openssl(client, cwd, "CCS after peer Finished", BAD_APPLICATION_RECORD, late=True)
        handoff = build("handoff", HANDOFF, args.qq, args.target, args.std, cwd)
        run_openssl(handoff, cwd, "buffered handoff through TLS half-close", handoff=True)
        run_qq_server(server, client, cwd)
        run_qq_server(server, client, cwd, early=True)
        run_cookie_retry(client, cwd)
        if args.baseline_std:
            old = build("old", CLIENT, args.qq, args.target, args.baseline_std, cwd)
            run_openssl(old, cwd, "baseline with pre-ServerHello CCS", BAD_HANDSHAKE_RECORD, before=CCS)
            run_openssl(old, cwd, "baseline with repeated CCS", BAD_HANDSHAKE_RECORD, after=2)
            run_openssl(old, cwd, "baseline with arbitrary record version", BAD_HANDSHAKE_RECORD, version=0x7F01)


if __name__ == "__main__":
    main()
