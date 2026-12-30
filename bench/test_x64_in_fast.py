#!/usr/bin/env python3
"""Check direct x86-64 register compares for constant integer membership."""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

if __package__:
    from .direct_host import verified_artifact
else:
    from direct_host import verified_artifact

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_COMPILER = ROOT / "bin" / "qq"
SOURCE = r'''
import std/io

check_u(x uint) bool: x in 1,3,5,7
check_i(x int) bool: x in 31,-32,0,-3,-3
check_run(x uint) bool: x in 11,13,10,12
check_wide(x uint) bool: x in 1,5,65,66
check_top(x uint) bool: x in 0xffffffffffffffff,0xffffffffffffffc0,0xffffffffffffffc7,0xfffffffffffffff0
check_high(x uint) bool: x in 0x8000000000000000,0x8000000000000003,0x8000000000000009,0x800000000000003f
check_skip(x,d uint) bool: x in 1,3,100/d,7
check_len(x uint) bool: x in 1,3,"abcd".len,7
check_mixed(x uint) bool: x in 1 as byte,3 as byte
mut seen uint = 0
mark(x uint) uint uses state:
 seen = seen * 10 + x
 x
check_dynamic(x uint) bool uses state: x in mark(1),3,mark(7),9
check_once() bool uses state: mark(5) in 1,3,5,7

main() int uses io alloc state:
 if args_len()>1:
  print_u(check_skip(2,0) as uint)
  return 1
 assert(check_skip(1,0)&&check_skip(7,2))
 io.println(f"{check_u(3)} {check_u(2)} {check_i(-3)} {check_i(5)}")
 io.println(f"mixed={check_mixed(3)} dynamic={check_dynamic(3)} seen={seen}")
 assert(check_once()&&seen==15)
 assert(!check_u(0x100000001)&&!check_high(0))
 for n..256:
  v=(n as int)-128
  assert(check_i(v)==(v==31||v== -32||v==0||v== -3))
  assert(check_u(n)==(n<8&&(n&1)==1))
  assert(check_run(n)==(n>=10&&n<=13))
  assert(check_wide(n)==(n==1||n==5||n==65||n==66))
  assert(check_high(0x8000000000000000+n)==(n==0||n==3||n==9||n==63))
  assert(check_len(n)==(n==1||n==3||n==4||n==7))
  assert(check_top(0-n)==(n==1||n==64||n==57||n==16))
 0
'''
EXPECTED = "true false true false\nmixed=true dynamic=true seen=1\n"


def run(command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(
            f"command failed ({result.returncode}): {' '.join(command)}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--compiler", type=Path, default=DEFAULT_COMPILER)
    args = parser.parse_args()
    compiler = args.compiler.resolve()
    if not compiler.is_file():
        raise SystemExit(f"compiler not found: {compiler}")
    if shutil.which("objdump") is None:
        raise SystemExit("objdump is required for the x86-64 code-shape check")
    env = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq-x64-in-") as temp:
        td = Path(temp)
        source = td / "in_fast.qq"
        executable = td / "in_fast"
        receipt = td / "in_fast_receipt.json"
        source.write_text(SOURCE, encoding="utf-8")
        run(
            [
                str(compiler),
                "build",
                "--release",
                "-g",
                "-O3",
                "-t",
                "x86_64-linux",
                "--verify-output",
                "--strip-traps",
                "--receipt",
                str(receipt),
                "-o",
                str(executable),
                str(source),
            ],
            env,
        )
        verified_artifact(receipt.read_bytes(), executable, "x86_64-linux", True)
        actual = run([str(executable)], env).stdout
        if actual != EXPECTED:
            raise AssertionError(f"output mismatch: got {actual!r}, expected {EXPECTED!r}")
        miss = subprocess.run([executable, "miss"], env=env, capture_output=True, timeout=10)
        if (miss.returncode, miss.stdout, miss.stderr) != (1, b"", b"qq trap 0x10\n"):
            raise AssertionError(f"unexpected division result {miss}")
        assembly = run(
            ["objdump", "-d", "-C", "--disassemble=check_u", str(executable)], env
        ).stdout
        if not re.search(r"\bset(be|na)\b", assembly) or not re.search(r"\bshr[q]?\s+%cl,", assembly):
            raise AssertionError(f"expected bounded membership mask in check_u: {assembly}")
        if re.search(r"\bj(e|ne|z|nz|a|be)\b|\bcmp\s+%rcx,-0x", assembly):
            raise AssertionError(f"unexpected membership branch or stack reload: {assembly}")
        print("PASS bounded integer membership, signed and wrapped offsets, and effectful fallback")


if __name__ == "__main__":
    main()
