#!/usr/bin/env python3
"""Check frame-pointer and DWARF unwinding through an optimized C11 base case."""

import argparse
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MAIN = """import worker

main() uses io:
 print_u(worker.walk(8+args_len(),args_len()))
"""
WORKER = """spin(seed uint) uint:
 x=seed+1
 for i..1000:
  x=(x^(i+1))*1664525+1013904223
 x

walk(n,seed uint) uint:
 if n==0: return spin(seed)
 x=walk(n-1,seed+n)
 (x^(x>>n))+n
"""
WALK_DEPTH = 10
WALK = re.compile(r"\.?qq\.worker\.walk(?:\.\d+)?")
SPIN = re.compile(r"\.?qq\.worker\.spin(?:\.\d+)?")
ENTRY = re.compile(r"main|\.?qq\.main(?:\.\d+)?")
GDB_COMMANDS = """set confirm off
set debuginfod enabled off
set disable-randomization off
set startup-with-shell off
tbreak worker.qq:4
run
printf "PC\\n"
info symbol $pc
set $stack = (unsigned long)$rsp
set $link = (void **)$rbp
set $steps = 0
while (unsigned long)$link >= $stack && (unsigned long)$link - $stack < 4096 && $steps < 16
 printf "FP\\n"
 info symbol $link[1]
 set $next = (void **)$link[0]
 if $next <= $link
  loop_break
 end
 set $link = $next
 set $steps = $steps + 1
end
printf "DWARF\\n"
bt 13
continue
"""


def expected_output():
    mask = (1 << 64) - 1
    x = 2 + sum(range(1, WALK_DEPTH))
    for i in range(1, 1001):
        x = ((x ^ i) * 1_664_525 + 1_013_904_223) & mask
    for n in range(1, WALK_DEPTH):
        x = ((x ^ (x >> n)) + n) & mask
    return str(x)


def check_frames(result, mode):
    raw_text, _, dwarf_text = result.stdout.partition("\nDWARF\n")
    raw = re.findall(r"(?m)^(?:PC|FP)\n(\S+)", raw_text)
    dwarf = re.findall(r"(?m)^#\d+\s+(?:0x[\da-f]+ in )?(\S+)", dwarf_text)
    if result.returncode or not re.search(r"(?m)^#0 .* at worker\.qq:4$", dwarf_text):
        raise AssertionError(f"{mode}: GDB did not stop at the base-case loop\n{result}")
    if not dwarf or not SPIN.fullmatch(dwarf[0]):
        raise AssertionError(f"{mode}: DWARF did not resolve the leaf\n{result}")
    # LLVM can inline spin. The current PC then already belongs to walk.
    raw_body = raw[1:] if raw and SPIN.fullmatch(raw[0]) else raw
    for method, frames in (("frame pointer", raw_body), ("DWARF", dwarf[1:])):
        entry = next((i for i, frame in enumerate(frames) if ENTRY.fullmatch(frame)), len(frames))
        if entry == len(frames) or entry != WALK_DEPTH or not all(WALK.fullmatch(f) for f in frames[:entry]):
            raise AssertionError(f"{mode}: {method} found {entry} frames before main, expected {WALK_DEPTH}\n{result}")
    if expected_output() not in dwarf_text.splitlines() or "exited normally" not in dwarf_text:
        raise AssertionError(f"{mode}: the inferior did not return the expected result\n{result}")


def suite(qq, gdb, root):
    (root / "main.qq").write_text(MAIN)
    (root / "worker.qq").write_text(WORKER)
    script = root / "frames.gdb"
    script.write_text(GDB_COMMANDS)
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_HOME=str(root / "home"), QQ_NO_CACHE="1",
                    DEBUGINFOD_URLS="", LC_ALL="C")
    for index, flags in enumerate((("--profile",), ("--release", "-g"))):
        exe = root / f"probe-{index}"
        subprocess.run([qq, "build", "-t", "native", *flags, "-o", exe, "main.qq"], cwd=root,
                       env=settings, check=True, timeout=60)
        result = subprocess.run([gdb, "-nx", "-q", "-batch", "-iex", "set auto-load off", "-x", script, exe],
                                cwd=root, env=settings, capture_output=True, text=True, timeout=20)
        if "ptrace: Operation not permitted" in result.stderr:
            print("SKIP C11 frame chain because ptrace is unavailable")
            return
        mode = " ".join(flags)
        check_frames(result, mode)
        print(f"PASS C11 {mode} exposes all {WALK_DEPTH} recursive frames through frame pointers and DWARF")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if platform.system() != "Linux" or platform.machine().lower() not in ("x86_64", "amd64"):
        print("SKIP C11 frame chain outside Linux x86-64")
        return
    gdb = shutil.which("gdb")
    if not gdb or not shutil.which("clang"):
        print("SKIP C11 frame chain without GDB and Clang")
        return
    with tempfile.TemporaryDirectory(prefix="qq-c11-frame-chain-") as temp:
        suite(args.qq.resolve(), gdb, Path(temp).resolve())


if __name__ == "__main__":
    main()
