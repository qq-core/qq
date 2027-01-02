#!/usr/bin/env python3
"""Exercise raw TCP and std/net IPv6 half-close on the three Linux direct targets."""

import argparse
import ipaddress
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile

from direct_host import direct_runner
from direct_linux import TARGETS, fixture_receipt
from test_tcp_connect import (MODES, ROOT, bind_loopback, exchange, exchange_localhost, expect_rejection,
                              ipv6_available, run)

# Rejection probes send only Q. Fail a spurious connection before it waits for a reply.
CLIENT = """import std/str
dial(h str,p uint,mode str) int uses net:
{dial}
main() int uses io mem net:
 p=str.parse_u64(arg(2)) !badint: return 41
 fd=dial(arg(1),p,arg(3))
 if fd<0: return 42
 request=arg(4)
 if request=="Q": return 46
 if write_fd(fd,request.ptr,request.len)!=request.len as int: return 43
 b byte[1]=[0]
 if read_fd(fd,&b[0],1)!=1: return 44
 port=tcp_local_port(fd)
 _=close_fd(fd)
 if b[0]!='R'||port<=0: return 45
 print_u(port as uint)
 0
"""

PLAIN = """ if mode=="first": return tcp_connect(h,p,true)
 return tcp_connect(h,p)"""
TIMED = """ ms=if mode=="negative": -1 elif mode=="overflow": 0x80000000 else: 1000
 return tcp_connect(h,p,mode=="timed-first",ms)"""
MIXED = """ if mode=="first": return tcp_connect(h,p,true)
 if mode=="blocking": return tcp_connect(h,p)
""" + TIMED


HALF_CLOSE_CLIENT = """import std/net
import std/str

main() int uses io net:
 p=str.parse_u64(arg(1)) !badint: return 41
 use c=net.connect_timeout("::1",p,3000,false) !net: return 42
 tail byte[5]=[0x7a,0x7a,0x7a,0x7a,0x7a]
 got_eof=false
 c.read_exact_timeout(tail[1..4],3000) !eof { got_eof=true } !_ { return 43 }
 if !got_eof||!c.open||c.nonblock: return 44
 if tail[0]!=0x7a||tail[1]!='C'||tail[2]!='D'||tail[3]!=0x7a||tail[4]!=0x7a: return 45
 sent=c.write_str_timeout("A",3000) !net: return 46
 if sent!=1: return 47
 0
"""


def build(qq, target, flags, path, program):
    source = path.with_suffix(".qq")
    source.write_text(program, encoding="utf-8")
    built = run([qq, "build", "-t", target, *flags, "--verify-output", "--receipt", "-", "-o", path, source])
    fixture_receipt(built.stdout, path, target, "--release" in flags)


def exchange_half_close(command, listener, payload=b"CD"):
    args = [*command, str(listener.getsockname()[1])]
    listener.settimeout(5)
    with subprocess.Popen(args, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
        reply, extra, error = None, None, None
        try:
            try:
                peer, _ = listener.accept()
                with peer:
                    peer.settimeout(5)
                    peer.sendall(payload)
                    peer.shutdown(socket.SHUT_WR)
                    reply, extra = peer.recv(1), peer.recv(1)
            except OSError as exc:
                error = exc
            out, err = child.communicate(timeout=5)
            result = (reply, extra, child.returncode, out, err)
            if error is not None or result != (b"A", b"", 0, b"", b""):
                raise AssertionError((args, "IPv6 half-close", result, error))
        finally:
            if child.poll() is None:
                child.kill()


def scoped_loopback(command, modes):
    with bind_loopback(socket.AF_INET6, listen=True) as listener, bind_loopback(socket.AF_INET6) as refused:
        # A scope can have the same bytes as the family and port saved for a localhost retry.
        family = socket.AF_INET.to_bytes(2, "little")
        port = listener.getsockname()[1].to_bytes(2, "big")
        host = f"::1%{int.from_bytes(family + port, 'little')}"
        for mode in modes:
            exchange(command, listener, host, mode)
            expect_rejection(command, refused, host, mode)


def scoped_link_local(command, host):
    # Use a private Linux network namespace to test names such as 42 and 99999999999999a.
    address = ipaddress.IPv6Address(host)
    if not address.is_link_local or not address.scope_id:
        raise ValueError(f"expected a link-local address with interface name, got {host!r}")
    index = socket.if_nametoindex(address.scope_id)
    ip = str(ipaddress.IPv6Address(address.packed))
    with socket.socket(socket.AF_INET6) as listener:
        listener.bind((ip, 0, 0, index))
        listener.listen()
        exchange(command, listener, host, "timed")
        # A 16-digit index cannot be mistaken for a Linux interface name.
        exchange(command, listener, f"{ip}%{index:016d}", "blocking")
        expect_rejection(command, listener, host + "x" * 16, "timed")


def check(target, prefix, qq, flags, directory, have_ipv6, link_local):
    families = [(socket.AF_INET, "127.0.0.1")]
    if have_ipv6:
        families.append((socket.AF_INET6, "::1"))
    variants = (
        ("plain", PLAIN, ("blocking", "first")),
        ("timed", TIMED, ("timed", "timed-first")),
        ("mixed", MIXED, MODES),
    )
    for form, dial, modes in variants:
        path = directory / f"{target}-{form}"
        build(qq, target, flags, path, CLIENT.format(dial=dial))
        command = [*prefix, path]
        for family, host in families:
            for mode in modes:
                with bind_loopback(family, listen=True) as listener:
                    exchange(command, listener, host, mode)
            with bind_loopback(family) as refused:
                expect_rejection(command, refused, host, modes[-1])
        if have_ipv6:
            scoped_loopback(command, modes)
            for mode in modes:
                exchange_localhost(command, mode)
        if form != "mixed":
            continue
        for local in link_local:
            scoped_link_local(command, local)
        alternatives = [(socket.AF_INET, "LoCaLhOsT")]
        if have_ipv6:
            alternatives.extend((
                (socket.AF_INET6, "0000:0000:0000:0000:0000:0000:0000:0001"),
                (socket.AF_INET6, "0000:0000:0000:0000:0000:0000:0000:0001%4294967295"),
                (socket.AF_INET6, "::1%0"),
                (socket.AF_INET, "::ffff:127.0.0.1"),
                (socket.AF_INET, "::ffff:127.0.0.1%1"),
                (socket.AF_INET, "0:0::FFFF:127.0.0.1"),
            ))
        for family, host in alternatives:
            with bind_loopback(family, listen=True) as listener:
                exchange(command, listener, host, "timed")
        invalid = ("", "127.0.00.1", "999.0.0.1", ":::", "::1:", "::1%lo",
                   "127.0.0.1%1", "::1%", "::1%+1", "::1%1%1", "::1%4294967296",
                   "::1:%1", "::ffff:127.0.0%1", "::ffff:127.0.0.1.%1",
                   "0:0:0:0:0:0:0::1", "::ffff:127.00.0.1")
        for family, host in families:
            with bind_loopback(family, listen=True) as listener:
                rejected = [(s, "timed") for s in invalid] + [(host, "negative"), (host, "overflow")]
                for address, mode in rejected:
                    expect_rejection(command, listener, address, mode)
                    if select.select([listener], [], [], 0)[0]:
                        raise AssertionError((target, address, mode, "unexpected connection"))
    print(f"PASS {target} raw TCP loopback, refusal and literal controls", flush=True)
    if have_ipv6:
        path = directory / f"{target}-half-close"
        build(qq, target, flags, path, HALF_CLOSE_CLIENT)
        with bind_loopback(socket.AF_INET6, listen=True) as listener:
            exchange_half_close([*prefix, path], listener)
        print(f"PASS {target} std/net IPv6 half-close preserves the write side", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--target", action="append", choices=TARGETS)
    parser.add_argument("--require-ipv6", action="store_true")
    parser.add_argument("--link-local", action="append", default=[], metavar="ADDR%IFACE",
                        help="test an assigned link-local address in a private network namespace")
    parser.add_argument("--profile", choices=("dev", "release", "debug"), default="release")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("this test requires Linux")
    have_ipv6 = ipv6_available()
    if args.require_ipv6 and not have_ipv6:
        parser.error("IPv6 loopback is required")
    flags = {"dev": [], "release": ["--release"], "debug": ["--release", "-g"]}[args.profile]
    with tempfile.TemporaryDirectory(prefix="qq_direct_tcp_ipv6_") as temporary:
        for target in dict.fromkeys(args.target or TARGETS):
            prefix = direct_runner(target, ROOT, test_driver=True)
            if prefix is None:
                if args.target:
                    parser.error(f"no runner available for {target}")
                print(f"SKIP {target} because no runner is available")
                continue
            check(target, prefix, args.qq.resolve(), flags, Path(temporary), have_ipv6, args.link_local)


if __name__ == "__main__":
    main()
