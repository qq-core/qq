#!/usr/bin/env python3
"""Check Windows C11 datagrams, TCP wake sockets, sleep and runtime imports."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
UDP = r'''import std/net

_exchange(host str)!net|deadline uses alloc io net sync:
 use a=net.udp_bind(host,0)?
 use b=net.udp_bind(host,0)?
 src=a.local_addr()?
 dst=b.local_addr()?
 use p=net.poller()
 p.add(-1,net.POLL_IN)
 // Duplicate masks cross the inline poll buffer boundary.
 for i..33: p.add(b.fd(),if i%2==0: net.POLL_IN else: 0)
 assert(p.wait(0)?==0)
 end=net.deadline_after(3000)?
 assert(a.send_to("a\x00b",dst,end)?==3&&a.send_to("",dst,end)?==0)
 assert(p.wait(1000)?==17&&p.revents(0)==0)
 for i..33: assert(p.revents(i+1)==(if i%2==0: net.POLL_IN else: 0))
 data byte[3]=[0,1,2]
 short=b.receive_from(data[..2],end)?
 assert(short.peer==src&&short.truncated&&short.n==2&&data[..] as str=="a\x00\x02")
 empty=b.receive_from(data[..0],end)?
 assert(empty.peer==src&&!empty.truncated&&empty.n==0&&p.wait(0)?==0)
 b.connect(src)?
 a.connect(dst)?
 assert(b.send("x",end)?==1)
 zero=a.receive(data[..0],end)?
 assert(zero.peer==dst&&zero.truncated&&zero.n==0)

exercise() int uses alloc io net sync:
 _exchange("127.0.0.1") !_ {return 1}
 _exchange("::1") !_ {return 2}
 0
'''

MAIN = 'main() int uses alloc io net sync: exercise()\n'
SLEEP = """exercise() int uses sync:
 sleep_ns(1)
 0
"""
RANDOM = """import std/rand

exercise() int uses io:
 buf byte[515]
 buf[0]=9
 buf[514]=37
 rand.fill_random(buf[1..514]) !rand: return 1
 rand.fill_random(buf[..0]) !rand: return 2
 if buf[0]!=9||buf[514]!=37: return 3
 for c in buf[1..514]: if c!=0: return 0
 4
"""
SEED = """exercise() int:
 a=sys_hash_seed()
 b=sys_hash_seed()
 if a==b: 1 else: 0
"""
TCP = """import std/net

_stream()!net|wouldblock|eof uses io net:
 ln=net.listen("127.0.0.1",0)?
 ln.set_nonblock(true)?
 assert(tcp_accept(ln.fd)<0)
 port=ln.port()?
 tx=net.connect_timeout("127.0.0.1",port,3000)?
 assert(ln.poll_read(3000))
 use rx=ln.accept()?
 ln.close()
 // The accepted socket still owns this port after the listener closes.
 assert(tcp_connect("127.0.0.1",port,false,3000)<0)
 rx.set_nonblock(true)?
 buf byte[3]
 pending=false
 _=rx.try_read_into(buf[..]) !wouldblock {pending=true;0}
 assert(pending&&tx.write_str_timeout("one",3000)?==3)
 rx.read_exact_timeout(buf[..],3000)?
 assert(buf[..] as str=="one"&&rx.write_str_timeout("two",3000)?==3)
 tx.read_exact_timeout(buf[..],3000)?
 assert(buf[..] as str=="two")
 tx.close()
 assert(rx.poll_read(3000)&&rx.try_read_into(buf[..])?==0)

exercise() int uses io net sync:
 _=signal_install()
 _stream() !_ {return 1}
 0
"""
WAKER = (ROOT / "tests/qq/net_udp_waker.qq").read_text(encoding="ascii") + """
exercise() int uses alloc io net sync:
 _udp_waker() !_ {return 1}
 0
"""
CALLER = '''#include <stdint.h>
extern int64_t exercise(void);
#ifdef CHECK_SOCKETS
#include <winsock2.h>
int main(void) {
    WSADATA info;
    if (WSAStartup(MAKEWORD(2, 2), &info)) return 10;
    SOCKET guard = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (guard == INVALID_SOCKET || exercise()) return 11;
    // A library must leave the caller's socket and startup reference intact.
    int kind = 0, len = sizeof(kind);
    if (getsockopt(guard, SOL_SOCKET, SO_TYPE, (char*)&kind, &len) || kind != SOCK_DGRAM) return 12;
    if (closesocket(guard) || WSACleanup()) return 13;
    // This process has no other startup references after the caller releases its own.
    if (socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP) != INVALID_SOCKET) return 14;
    return WSAGetLastError() == WSANOTINITIALISED ? 0 : 15;
}
#else
int main(void) { return (int)exercise(); }
#endif
'''

POLL_ONLY = '''main() int uses io net mem:
 fd=open_fd("poll.data",2,0o600)
 if fd<0: return 1
 fds int[4]=[-2,fd,-1,fd]
 masks uint[4]=[1,1,1,0]
 ready uint[4]=[99,99,99,99]
 if poll_fds(fds.ptr,masks.ptr,ready.ptr,1,0)!=0||ready[0]!=0||ready[1]!=99: return 2
 start=clock_ns()
 if poll_fds(fds.ptr,masks.ptr,ready.ptr,0,25)!=0||clock_ns()-start<5_000_000: return 3
 if poll_fds(fds.ptr,masks.ptr,ready.ptr,fds.len,0)!=2: return 4
 if ready[0]!=0||ready[1]!=4||ready[2]!=0||ready[3]!=4: return 5
 fds[1]=(1<<62) as int
 ready[0]=99
 if poll_fds(fds.ptr,masks.ptr,ready.ptr,fds.len,0)!=-1||ready[0]!=99: return 6
 if close_fd(fd as uint)!=0: return 7
 0
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    prefix = "" if os.name == "nt" else "x86_64-w64-mingw32-"
    parser.add_argument("--cc", default=prefix + "gcc")
    parser.add_argument("--objdump", default=prefix + "objdump")
    args = parser.parse_args()
    runner = []
    if os.name != "nt":
        wine = Path(shutil.which("wine64") or "/usr/lib/wine/wine64")
        if not wine.is_file():
            parser.error("Wine64 is required when running outside Windows")
        runner = [wine]
    with tempfile.TemporaryDirectory(prefix="qq_win_udp_") as scratch:
        tmp = Path(scratch).resolve()
        env = dict(os.environ, QQ_STD=str(args.std.resolve()), QQ_NO_CACHE="1")
        if runner:
            env.update(WINEDEBUG="-all", WINEARCH="win64")
            env.setdefault("WINEPREFIX", str(tmp / "wine"))

        def run(*argv, capture=False):
            return subprocess.run(argv, cwd=tmp, env=env, timeout=60, check=True, capture_output=capture).stdout

        def check_imports(binary, sockets, random):
            imports = run(args.objdump, "-p", binary, capture=True).lower()
            for dll, expected in ((b"ws2_32.dll", sockets), (b"bcrypt.dll", random)):
                if (dll in imports) != expected:
                    raise AssertionError(f"{binary.name} has unexpected {dll!r} dependency")
            if b"libwinpthread-" in imports or b"libgcc_s_" in imports:
                raise AssertionError(f"{binary.name} requires a separate compiler runtime")

        cases = (
            ("sleep", SLEEP + MAIN, False, False),
            ("poll", POLL_ONLY, False, False),
            ("random", RANDOM + MAIN, False, True),
            ("seed", SEED + MAIN, False, True),
            ("tcp", TCP + MAIN, True, False),
            ("udp", UDP + MAIN, True, False),
            ("wake", WAKER + MAIN, True, True),
        )
        for name, compiler in (("Stage 0", args.stage0), ("Selfhost", args.selfhost)):
            for case, program, sockets, random in cases:
                source, generated, binary = (tmp / f"{case}.{ext}" for ext in ("qq", "c", "exe"))
                source.write_text(program, encoding="ascii")
                run(compiler.resolve(), "build", "--release", "-t", "c11", "-o", generated, source)
                # Both linkers inspect the leading runtime headers.
                hdr = generated.read_bytes()[:1024]
                if (b"#define QQ_WINSOCK 1" in hdr) != sockets or (b"#include <bcrypt.h>" in hdr) != random:
                    raise AssertionError(f"{name} {case} has unexpected runtime headers in the link prefix")
                if case in ("poll", "udp", "wake") and b"#include <pthread.h>" not in hdr:
                    raise AssertionError(f"{name} {case} is missing the poll guard")
                if runner:
                    libs = ["-lws2_32"] if sockets else []
                    if random:
                        libs.append("-lbcrypt")
                    if b"#include <pthread.h>" in hdr and b"#ifndef _WIN32\n#include <pthread.h>" not in hdr:
                        libs.append("-l:libwinpthread.a")
                    run(args.cc, "-std=c11", "-O2", "-static", "-fno-strict-aliasing", generated, "-o", binary, *libs)
                else:
                    run(compiler.resolve(), "build", "--release", "-t", "native", "-o", binary, source)
                check_imports(binary, sockets, random)
                run(*runner, binary)
                print(f"PASS {name} C11 Windows {case}", flush=True)

        # Check the final linker command and exported calls without any manual runtime flags.
        caller, binary = tmp / "caller.c", tmp / "caller.exe"
        caller.write_text(CALLER, encoding="ascii")
        for case, program, sockets, random in (
            ("sleep", SLEEP, False, False),
            ("random", RANDOM, False, True),
            ("tcp", TCP, True, False),
            ("udp", UDP, True, False),
            ("wake", WAKER, True, True),
        ):
            source, dll = tmp / "lib.qq", tmp / f"{case}.dll"
            source.write_text(program, encoding="ascii")
            run(args.selfhost.resolve(), "build", "--release", "-t", "dll", "-o", dll, source)
            check_imports(dll, sockets, random)
            flags = ["-DCHECK_SOCKETS", "-lws2_32"] if sockets else []
            run(args.cc, caller, dll, "-o", binary, *flags)
            run(*runner, binary)
            print(f"PASS Selfhost Windows {case} DLL", flush=True)


if __name__ == "__main__":
    main()
