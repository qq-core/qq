#!/usr/bin/env python3
"""Check optimized native C11 call frames across a bundled C callback and a tail call."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """extern bridge(next fn(uint) uint,x uint) uint
leaf(x uint) uint: x*7+5
middle(x uint) uint: trust {bridge(leaf,x)}
outer(x uint) uint: trust {bridge(middle,x)+4}
main() uses io:
 n=args_len()
 y=outer(n)
 assert(n<=3)
 print_u(trust {identity(y)})
extern "qq_trap" identity(x uint) uint
"""
# The external name also appears in the generated runtime when a check survives.
BRIDGE = """#include <stdint.h>
uint64_t qq_trap(uint64_t x) { return x; }
uint64_t bridge(uint64_t (*fn)(uint64_t), uint64_t x) { return fn(x)+1; }
"""
COMPACT = "qq trap 0x01 (assert) at probe.qq:8\n"
TRACE = "qq trap 0x01 (assert)\n  in main (probe.qq:8)\n"


def check_unwind(exe):
    if not sys.platform.startswith("linux"):
        return
    if shutil.which("nm") and shutil.which("addr2line"):
        symbols = subprocess.check_output(["nm", "-a", exe], text=True, timeout=10)
        leaf = re.search(r"(?m)^([0-9a-fA-F]+) [tT] \.qq\.leaf\.", symbols)
        assert leaf, symbols
        where = subprocess.check_output(["addr2line", "-e", exe, leaf[1]], text=True, timeout=10)
        assert "probe.qq:2" in where, where
    if not shutil.which("gdb"):
        print("SKIP mixed callback unwind, gdb unavailable")
        return
    cmd = ["gdb", "-nx", "-q", "-batch", "-ex", "set debuginfod enabled off",
           "-ex", "break probe.qq:2", "-ex", "run", "-ex", "bt", exe]
    result = subprocess.run(cmd, cwd=exe.parent, text=True, capture_output=True, timeout=20)
    if "ptrace: Operation not permitted" in result.stderr:
        print("SKIP mixed callback unwind, ptrace unavailable")
        return
    frames = [s for s in result.stdout.splitlines() if s.startswith("#")]
    assert result.returncode == 0 and len(frames) >= 5, result
    for frame, site in zip(frames, ("probe.qq:2", "bridge.c:", "probe.qq:3", "bridge.c:", "probe.qq:4")):
        assert site in frame, frames
    print("PASS mixed qq and C callback unwind")


def library(qq, root, settings):
    if not sys.platform.startswith("linux"):
        return
    src = root / "src/exported.qq"
    src.write_text("checked(x uint) uint:\n assert(x!=0)\n x+7\n")
    lib = root / "libchecked.so"
    call = ("import ctypes,sys\n"
            "fn=ctypes.CDLL(sys.argv[1]).checked\n"
            "fn.argtypes=[ctypes.c_uint64]\n"
            "fn.restype=ctypes.c_uint64\n"
            "print(fn(int(sys.argv[2])))")
    for flags, message in (
        (["--profile"], "qq trap 0x01 (assert) at exported.qq:2\n"),
        (["--profile", "--strip-traps"], "qq trap 0x1\n"),
        (["--release", "-g"], "qq trap 0x01 (assert)\n  in checked (exported.qq:2)\n"),
    ):
        cmd = [qq, "build", "-t", "so", *flags, "-o", lib, src]
        subprocess.run(cmd, cwd=root, env=settings, check=True, timeout=60)
        if shutil.which("readelf"):
            lines = subprocess.check_output(["readelf", "--debug-dump=decodedline", lib], text=True, timeout=15)
            assert re.search(r"exported\.qq\s+2\s+", lines), (flags, lines)
        probe = [sys.executable, "-c", call, lib]
        assert subprocess.check_output([*probe, "2"], timeout=10) == b"9\n"
        err = subprocess.run([*probe, "0"], capture_output=True, text=True, timeout=10)
        assert (err.returncode, err.stderr) == (1, message), (flags, err)
    print("PASS optimized shared library locations and exported C names")


def suite(qq, root, clang):
    (root / "qq.toml").write_text('name = "profile"\nversion = "0.1.0"\n[link]\nc_sources = ["bridge.c"]\n')
    (root / "bridge.c").write_text(BRIDGE)
    (root / "src").mkdir()
    (root / "src/probe.qq").write_text(SOURCE)
    shim = root / "clang"
    shim.write_text('#!/bin/sh\nprintf "%s\\n" CALL "$@" >> "$QQ_LOG"\nexec "$QQ_CLANG" "$@"\n')
    shim.chmod(0o755)
    log = root / "flags"
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_CLANG=clang, QQ_LOG=str(log),
                    QQ_HOME=str(root / "home"), QQ_CACHE=str(root / "cache"),
                    PATH=str(root) + os.pathsep + os.environ["PATH"])
    exe = root / "probe"
    for flags, opt, diagnostic in (
        (["--release"], "-O3", COMPACT),
        (["-g"], "-O2", TRACE),
        (["-O0", "-g"], "-O0", TRACE),
        (["--release", "-g"], "-O3", TRACE),
        (["--profile"], "-O3", COMPACT),
        (["--profile", "-g"], "-O3", TRACE),
        (["--profile", "-O1"], "-O1", COMPACT),
        (["--strip-traps", "-g"], "-O2", "qq trap 0x1\n"),
    ):
        log.write_text("")
        cmd = [qq, "build", "-t", "native", *flags, "-o", exe, "src/probe.qq"]
        built = subprocess.run(cmd, cwd=root, env=settings, capture_output=True, text=True, timeout=60)
        assert built.returncode == 0, built
        # Bundled C and generated C must agree on optimizations, frame pointers and line information.
        calls = [s.splitlines() for s in log.read_text().split("CALL\n") if "-std=c11\n" in s]
        assert len(calls) == 2, (flags, calls)
        symbols = "-g" in flags or "--profile" in flags
        for args in calls:
            assert [a for a in args if a.startswith("-O")] == [opt], (flags, args)
            assert "-fno-omit-frame-pointer" in args, (flags, args)
            assert ("-g" in args) == symbols, (flags, args)
            leaf = "-mno-omit-leaf-frame-pointer" if symbols else "-momit-leaf-frame-pointer"
            assert leaf in args, (flags, args)
            assert ("-fno-optimize-sibling-calls" in args) == symbols, (flags, args)
        ok = subprocess.run([exe], capture_output=True, text=True, timeout=10)
        assert (ok.returncode, ok.stdout, ok.stderr) == (0, "18\n", ""), ok
        fail = subprocess.run([exe, "a", "b", "c"], capture_output=True, text=True, timeout=10)
        assert (fail.returncode, fail.stdout, fail.stderr) == (1, "", diagnostic), (flags, fail)
        if symbols and sys.platform.startswith("linux") and shutil.which("readelf"):
            lines = subprocess.check_output(["readelf", "--debug-dump=decodedline", exe], text=True, timeout=15)
            assert re.search(r"probe\.qq\s+2\s+", lines) and "bridge.c" in lines, (flags, lines)
        if symbols:
            data = exe.read_bytes()
            assert b".qq.leaf." in data and b".qq.middle." in data
            if flags == ["--profile"]:
                check_unwind(exe)
    print("PASS optimized C11 frame flags, symbols and trap diagnostics")
    library(qq, root, settings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    clang = shutil.which("clang")
    if os.name != "posix" or not clang:
        print("SKIP C11 profile flags, requires POSIX and clang")
        return
    with tempfile.TemporaryDirectory(prefix="qq_profile_") as temp:
        suite(args.qq.resolve(), Path(temp), clang)


if __name__ == "__main__":
    main()
