#!/usr/bin/env python3
"""Check Windows C11 datagram I/O and a poll-only build without Winsock."""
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

UDP_EXE = UDP + 'main() int uses alloc io net sync: exercise()\n'
CALLER = '''#include <stdint.h>
extern int64_t exercise(void);
int main(void) { return (int)exercise(); }
'''

POLL_ONLY = '''main() int uses net mem:
 fds int[1]=[-1]
 masks uint[1]=[1]
 ready uint[1]
 rc=poll_fds(fds.ptr,masks.ptr,ready.ptr,1,0)
 if rc==0||rc==-1: 0 else: 1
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

        for name, compiler in (("Stage 0", args.stage0), ("Selfhost", args.selfhost)):
            for case, program, libs in (("poll", POLL_ONLY, []), ("udp", UDP_EXE, ["-lws2_32", "-l:libwinpthread.a"])):
                source, generated, binary = (tmp / f"{case}.{ext}" for ext in ("qq", "c", "exe"))
                source.write_text(program, encoding="ascii")
                run(compiler.resolve(), "build", "--release", "-t", "c11", "-o", generated, source)
                # Both linkers inspect the leading runtime headers, including the guarded poll fallback.
                hdr = generated.read_bytes()[:1024]
                if b"#include <pthread.h>" not in hdr or (b"#define QQ_WINSOCK 1" in hdr) != (case == "udp"):
                    raise AssertionError(f"{name} {case} missing runtime headers in the link prefix")
                if runner:
                    run(args.cc, "-std=c11", "-O2", "-static", "-fno-strict-aliasing", generated, "-o", binary, *libs)
                else:
                    run(compiler.resolve(), "build", "--release", "-t", "native", "-o", binary, source)
                imports = run(args.objdump, "-p", binary, capture=True)
                if (b"ws2_32.dll" in imports.lower()) != (case == "udp"):
                    raise AssertionError(f"{name} {case} has unexpected Winsock imports")
                run(*runner, binary)
                print(f"PASS {name} C11 Windows {case}", flush=True)

        # Exercise the actual final linker command from a non-Windows host, without manual runtime flags.
        if runner:
            source, dll = tmp / "lib.qq", tmp / "udp.dll"
            source.write_text(UDP, encoding="ascii")
            run(args.selfhost.resolve(), "build", "--release", "-t", "dll", "-o", dll, source)
            imports = run(args.objdump, "-p", dll, capture=True).lower()
            if b"ws2_32.dll" not in imports or b"libwinpthread-" in imports or b"libgcc_s_" in imports:
                raise AssertionError("cross-linked DLL has unexpected runtime dependencies")
            caller, binary = tmp / "caller.c", tmp / "caller.exe"
            caller.write_text(CALLER, encoding="ascii")
            run(args.cc, caller, dll, "-o", binary)
            run(*runner, binary)
            print("PASS Selfhost cross-linked Windows UDP DLL", flush=True)


if __name__ == "__main__":
    main()
