#!/usr/bin/env python3
"""Check implicit C11 dependencies while an unused function imports a large runtime."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from test_tls_macos import bindings

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """
import std/bytes
mut seed uint = bswap64(0x0100000000000000)
struct Counter: n uint
struct Unused: discarded word[257]
Counter.close() uses io: print_u(popcnt(n))
apply(f fn(uint) uint,n uint) uint: f(n)
scale(n uint) uint: umulh(n,~0)
unused(s str,n uint) uint uses alloc:
 use b=str.buf_with_cap(64)
 b.push(s)
 u=Unused{}
 (bytes.crc32(b.as_str()) as uint)/n+u.discarded[n] as uint
main() uses io state mem:
 addr=scale as *byte
 f=addr as fn(uint) uint
 if f<scale||!(scale<=f>=scale): return
 use c=Counter{n=apply(f,seed+7)}
 print_u(c.n)
"""


TLS_CLIENT = """import std/net
import std/tls13
import std/tls_net

main() int uses alloc io net:
 c=net.connect_timeout("127.0.0.1",1,100)?
 h=tls_net.client_start(&c,"localhost",tls13.GROUP_X25519)?
 if arg(1)=="pem":
  use peer=tls_net.client_finish_webpki(c,&h,"localhost",1,arg(2))?
  return 0
 use peer=tls_net.client_finish(c,&h,arg(2))?
 0
"""
TLS_SYSTEM = """import std/tls_net

main() int uses alloc io net:
 use peer=tls_net.dial_webpki_timeout("localhost",1,arg(1),100)?
 0
"""


def check_library_exports(compiler, tmp):
    src, out = tmp / "cell.qq", tmp / "cell.c"
    # Internal calls pass zero. An exported function also accepts arbitrary indices from C.
    for name in ("lookup", "_lookup"):
        src.write_text(f"{name}(i uint) byte:\n a byte[4]\n a[i]\nfirst() byte: {name}(0)\nmain() int: 0\n",
                       encoding="ascii")
        subprocess.run([compiler, "build", "--release", "-t", "dll", "-o", out, src],
                       cwd=tmp, env=dict(os.environ, QQ_STD=str(ROOT / "std")), check=True, timeout=60)
        if (b"=qq_idx(" in out.read_bytes()) != (name == "lookup"):
            raise SystemExit(f"{compiler} used the wrong bounds check for {name} in a C library")


def check(compiler, cc, tmp):
    src, out, exe = tmp / "reach.qq", tmp / "reach.c", tmp / "reach"
    src.write_text(PROGRAM)
    for flags in ([], ["--release"]):
        subprocess.run([compiler, "build", "-t", "c11", *flags, "-o", out, src],
                       env=dict(os.environ, QQ_STD=str(ROOT / "std")), check=True, timeout=60)
        code = out.read_text()
        dead = ("_qq_ct[", "qq_crc32_", "qq_alloc(", "qq_udiv(", "qq_idx(", "qq_sl_len(",
                "qqm_discarded", "qq_f2i(", "qq_f2u(", "qq_str_eq(", "qq_shrs(")
        extra = [s for s in dead if s in code]
        if extra:
            raise SystemExit(f"{compiler} {flags} emitted unused helpers {extra}")
        subprocess.run([cc, "-std=c11", "-O2", "-pedantic-errors", out, "-lm", "-o", exe], check=True, timeout=30)
        got = subprocess.check_output([exe], timeout=10, text=True)
        if got != "7\n3\n":
            raise SystemExit(f"{compiler} {flags} unexpected result {got!r}")
        print("PASS", compiler, flags, "global initializer, callback, close and dead helpers")

    if sys.platform.startswith("linux"):
        # The portable accept path closes the descriptor if setting CLOEXEC fails.
        src.write_text("unused() int uses io: close_fd(0)\nmain() uses net: _=tcp_accept(0)\n")
        subprocess.run([compiler, "build", "--release", "-t", "c11", "-o", out, src],
                       env=dict(os.environ, QQ_STD=str(ROOT / "std")), check=True, timeout=60)
        subprocess.run([cc, "-std=c11", "-U__linux__",
                        "-Werror=implicit-function-declaration", "-fsyntax-only", out], check=True, timeout=30)
        print("PASS", compiler, "portable TCP accept without an explicit close")

        # Check a signed error in a direct comparison and a successful clock read with fortified headers.
        src.write_text("""main() int uses net mem:
 t uint[2]
 if sys_reactor(3,-1,t.ptr,1,0)>=0: return 2
 if sys_reactor(6,-1,t.ptr,0,0)==0&&t[1]<1_000_000_000: 0 else: 1
""")
        subprocess.run([compiler, "build", "--release", "-t", "c11", "-o", out, src],
                       env=dict(os.environ, QQ_STD=str(ROOT / "std")), check=True, timeout=60)
        if "#define _NETBSD_SOURCE" not in out.read_text().partition("#include")[0]:
            raise SystemExit(f"{compiler} reactor needs NetBSD clock declarations before system headers")
        subprocess.run([cc, "-std=c11", "-O2", "-U_FORTIFY_SOURCE", "-D_FORTIFY_SOURCE=2",
                        "-pedantic-errors", out, "-o", exe], check=True, timeout=30)
        subprocess.run([exe], check=True, timeout=10)
        print("PASS", compiler, "standalone C11 reactor clock")

    for program, system in ((TLS_CLIENT, False), (TLS_SYSTEM, True)):
        src.write_text(program)
        subprocess.run([compiler, "build", "--release", "-t", "c11", "-o", out, src],
                       env=dict(os.environ, QQ_STD=str(ROOT / "std")), check=True, timeout=60)
        code = out.read_bytes()
        if b"qq_capture_" in code or b"<sys/wait.h>" in code:
            raise SystemExit(f"{compiler} unexpected TLS process dependency with system trust {system}")
        bindings(code, system)
    print("PASS", compiler, "only system trust needs the macOS loader and neither TLS client needs process capture")


def check_udp_close_headers(compiler, tmp):
    src, out = tmp / "close.qq", tmp / "close.c"
    bind = ("main() int uses io net:\n words uint[4]\n"
            " fd=trust {sys_udp(0,0 as *byte,words.ptr,0,-1)}\n")
    close = " close_fd(fd as uint)\n"
    read = " scratch byte[1]\n _=trust {read_fd(0,&scratch[0],1)}\n"
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    for case, program, sockets, guarded in (
        ("UDP close", bind + close, True, True),
        ("UDP close with file read", bind + read + close, True, False),
        ("file close", "main() int uses io: close_fd(0)\n", False, True),
    ):
        src.write_text(program, encoding="ascii")
        subprocess.run([compiler, "build", "--release", "-t", "c11", "-o", out, src],
                       env=settings, check=True, timeout=60)
        header = out.read_text().split("#define QQ_COLD", 1)[0]
        winsock = header.find("#define QQ_WINSOCK 1")
        guard = header.find("#ifndef QQ_WINSOCK\n#include <unistd.h>\n#endif")
        if (header.count("#include <unistd.h>") != 1 or (winsock >= 0) != sockets
                or (guard >= 0) != guarded or (sockets and guarded and winsock >= guard)):
            raise SystemExit(f"{compiler} unexpected unistd.h placement for {case}")
        print("PASS", compiler, case, "header placement")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--cc", default="clang")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        check_library_exports(args.qq.resolve(), Path(work))
        check_udp_close_headers(args.qq.resolve(), Path(work))
        for binary in (args.qq, args.qqc):
            check(binary.resolve(), args.cc, Path(work))
