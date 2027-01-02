#!/usr/bin/env python3
"""Check direct Linux AArch64 trap frames under native execution or QEMU."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner
from verify_receipts import build_probe, build_receipt, replay_receipt

ROOT = Path(__file__).resolve().parents[1]
TARGET = "aarch64-linux"

# Cross both a probed frame and an outgoing argument area beyond X7.
WIDE = """leaf(data const []uint, p,q,r,s,t,u,v,w uint) uint:
 if w==1: return data[p+q+r+s+t+u+v]
 if w==2: return data[17]
 if w==3: return data[w..2].len
 if w==4: return data[0..w].len
 if w==5: return (p /
  (w-5))
 data[1]
relay(w uint) uint:
 a uint[1024]
 a[1]=22
 leaf(a[..3],0xffff_ffff_ffff_ffff,0,0,0,0,0,0,w)
main() uses io:
 print_u(relay(args_len()))
"""

LANES = """pack(data str, i uint) uint:
 (data[i] as uint) | ((data[i+1] as uint) << 8) | ((data[i+2] as uint) << 16) | ((data[i+3] as uint) << 24)
main() uses io:
 n = args_len()
 print_u(pack(if n == 3: "AB" else: "ABCD", if n == 3: 0 else: n-1))
"""

# The indirect call and the generated destructor call must both have a site.
CLEANUP = """struct Item: n uint
Item.close():
 assert(n==0)
consume(n uint) uint:
 x=Item{n}
 x.n + 1
dispatch(f fn(uint) uint, n uint) uint: f(n)
main() uses io:
 print_u(dispatch(consume,args_len()))
"""

WORKER = """recurse(n uint):
 if n==0: assert(false)
 recurse(n-1)
main() uses io mem sync:
 h=thread_spawn(recurse,if args_len()==1: 0 else: 80)
 _=thread_join(h)
"""

# A cleared saved X29 must end unwinding before another stack read.
FRAME = """CLEAR_CALLER_FP=0xf90003ff
outer() uses mmio:
 asm_u32(CLEAR_CALLER_FP)
 assert(false)
main() uses mmio:
 outer()
"""

POST = """finish(n uint) uses io ens n>1:
 defer puts("cleanup")
 puts("body")
main() uses io: finish(args_len())
"""

INIT = """init(n uint) uint req n>0: n
mut x uint=init(0)
main() uses io state: print_u(x)
"""


def compiler_env():
    return dict(os.environ, QQ_STD=str(ROOT / "std"))


def build(qq, src, exe, *flags):
    subprocess.run([qq, "build", "-t", TARGET, *flags, "-o", exe, src],
                   cwd=ROOT, env=compiler_env(), check=True, timeout=60)
    return exe


def expect(runner, exe, argc, stderr, stdout=""):
    # Compare the actual line endings emitted by the Linux runtime.
    result = subprocess.run([*runner, exe, *(["x"] * (argc - 1))], cwd=ROOT, env=compiler_env(),
                            capture_output=True, timeout=60)
    expected = int(bool(stderr)), stdout.encode(), stderr.encode()
    if (result.returncode, result.stdout, result.stderr) != expected:
        raise ValueError(f"expected {expected!r}, got {result!r}")


def suite(qq, old, root, runner):
    wide = root / "wide.qq"
    wide.write_text(WIDE, encoding="utf-8")
    native_x64 = direct_runner("x86_64-linux", ROOT) == ()
    probe = build_probe(qq, ROOT, root, compiler_env(), direct=native_x64)
    plain = root / "plain"
    replay_receipt(qq, probe, TARGET, wide, plain, compiler_env(), cwd=ROOT)
    verified_count = 1
    for n in range(1, 6):
        reason = "0x10 (div0)" if n == 5 else "0x05 (bounds)"
        expect(runner, plain, n, f"qq trap {reason} at wide.qq:{n+1}\n")
    if old:
        baseline = build(old, wide, root / "before", "--release")
        stripped = build(qq, wide, root / "stripped", "--release", "--strip-traps")
        if baseline.read_bytes() != stripped.read_bytes():
            raise ValueError("stripped release image differs from the old compiler")
        expect(runner, build(old, wide, root / "before", "-g"), 1, "qq trap 0x05\n")

    for name, source in (("wide", WIDE), ("lanes", LANES), ("cleanup", CLEANUP), ("worker", WORKER),
                         ("frame", FRAME), ("post", POST), ("init", INIT)):
        src = root / f"{name}.qq"
        if src != wide:
            src.write_text(source, encoding="utf-8")
        for release in (False, True):
            flags = ("--release",) if release else ()
            ordinary = build(qq, src, root / name, "-g", *flags)
            exe = root / "verified"
            build_receipt(qq, probe, TARGET, src, exe, compiler_env(), release=release, debug=True, cwd=ROOT)
            image = exe.read_bytes()
            if image != ordinary.read_bytes():
                raise ValueError(f"{name} {flags} verification changed the debug image")
            if bytes(root) in image:
                raise ValueError(f"{name} {flags} debug image contains the build directory")
            verified_count += 1
            if name == "wide":
                for n, reason in enumerate((
                    "0x05 (bounds)\n  index 18446744073709551615 >= len 3",
                    "0x05 (bounds)\n  index 17 >= len 3",
                    "0x05 (bounds)\n  lo 3 > hi 2",
                    "0x05 (bounds)\n  hi 4 > len 3",
                    "0x10 (div0)",
                ), 1):
                    expect(runner, exe, n, f"qq trap {reason}\n  in leaf (wide.qq:{n+1})\n"
                           "  in relay (wide.qq:12)\n  in main (wide.qq:14)\n")
                expect(runner, exe, 6, "", "22\n")
            elif name == "lanes":
                expect(runner, exe, 1, "", "1145258561\n")
                expect(runner, exe, 2, "qq trap 0x05 (bounds)\n  index 4 >= len 4\n"
                       "  in pack (lanes.qq:2)\n  in main (lanes.qq:5)\n")
                expect(runner, exe, 3, "qq trap 0x05 (bounds)\n  index 2 >= len 2\n"
                       "  in pack (lanes.qq:2)\n  in main (lanes.qq:5)\n")
            elif name == "cleanup":
                expect(runner, exe, 1, "qq trap 0x01 (assert)\n  in Item.close (cleanup.qq:3)\n"
                       "  in consume (cleanup.qq:6)\n  in dispatch (cleanup.qq:7)\n  in main (cleanup.qq:9)\n")
            elif name == "worker":
                first = "qq trap 0x01 (assert)\n  in recurse (worker.qq:2)\n"
                expect(runner, exe, 1, first)
                expect(runner, exe, 2, first
                       + "  in recurse (worker.qq:3)\n" * 63 + "  ... (stack truncated)\n")
            elif name == "frame":
                expect(runner, exe, 1, "qq trap 0x01 (assert)\n  in outer (frame.qq:4)\n"
                       "  ... (stack truncated)\n")
            elif name == "post":
                expect(runner, exe, 1, "qq trap 0x03 (ens)\n  in finish (post.qq:1)\n  in main (post.qq:4)\n", "body\n")
                expect(runner, exe, 2, "", "body\ncleanup\n")
            else:
                expect(runner, exe, 1, "qq trap 0x02 (req)\n  in init (init.qq:1)\n  in <init> (init.qq:2)\n")
    print(f"PASS {TARGET} release and debug traps with {' '.join(runner) or 'native execution'} "
          f"and {verified_count} replayed verification receipts")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--old-qq", type=Path)
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        parser.error("requires AArch64 Linux or qemu-aarch64")
    with tempfile.TemporaryDirectory(prefix="qq_a64_traps_") as temp:
        suite(args.qq.resolve(), args.old_qq.resolve() if args.old_qq else None, Path(temp), runner)


if __name__ == "__main__":
    main()
