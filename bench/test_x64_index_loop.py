#!/usr/bin/env python3
"""Check x86-64 slice scan latches, shrinking loops and tail offsets."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from direct_host import direct_runner
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-linux"
SOURCE = """\
low(a const []uint, start, key uint) uint:
 i = start
 while a[i] < key: i++
 i

high(a const []uint, start, key uint) uint:
 i = start
 while key < a[i]: i--
 i

mutate(a []uint, start, key uint) uint:
 i = start
 while a[i] < key:
  a[i] += 11
  i++
 i

wrapped(x uint) uint:
 a byte[16]
 i byte=255
 a[i+1]=x as byte
 a[i+2]=(x>>8) as byte
 (a[0] as uint)|((a[1] as uint)<<8)

hist(s str) uint:
 offs uint[16]
 for ch in s:
  l=ch as uint
  if 0<l<16:
   oi=offs[l]
   offs[l]=oi+1
 offs[1]*10+offs[15]

const N=512

main() uses io:
 a uint[4] = [2, 3, 5, 8]
 if args_len() > 1:
  mode = arg(1)
  if mode == "first": print_u(low(a[..], 4, 5))
  elif mode == "end": print_u(low(a[..], 1, 9))
  elif mode == "wrap": print_u(high(a[..], 1, 1))
  else: print_u(low(a[..], 3, 8))
  return
 print_u(low(a[..], 0, 5))
 print_u(high(a[..], 3, 3))
 print_u(mutate(a[..], 1, 5))
 print_u(a[1])
 row byte[8]
 for k..4:
  for i..(8>>k): row[i]=(k+1) as byte
 for i..8: print_u(row[i] as uint)
 tail byte[N]
 for j..137:
  v=(j+1) as byte
  tail[j]=v
  tail[N-137+j]=v
 for i in 374..376: print_u(tail[i] as uint)
 print_u(tail[511] as uint)
 print_u(wrapped(0xdef0))
 print_u(hist("\\x00\\x01\\x02\\x0f\\x10\\xff\\x01"))
"""
NORMAL = b"2\n1\n2\n14\n4\n3\n2\n2\n1\n1\n1\n1\n0\n1\n137\n57072\n21\n"
INSN = re.compile(r"^\s*([0-9a-f]+):\s+(?:[0-9a-f]{2}\s+)*([a-z][a-z0-9]*)\s*(.*)$", re.I)


def target(operands):
    match = re.match(r"^((?:0x)?[0-9a-f]+)(?:\s|$)", operands)
    return int(match.group(1), 16) if match else -1


def check_shape(exe, objdump):
    asm = subprocess.check_output([objdump, "-d", "-M", "intel", exe], text=True)
    funcs, current = [], []
    for line in asm.split("Disassembly of section .text:", 1)[1].splitlines():
        match = INSN.match(line)
        if not match:
            continue
        addr, op, operands = match.groups()
        current.append((int(addr, 16), op, operands))
        if op in ("ret", "retq"):
            funcs.append(current)
            current = []
            if len(funcs) == 3:
                break
    assert len(funcs) == 3
    for fn, code in zip(("low", "high", "mutate"), funcs):
        edges = [
            op for addr, op, operands in code
            if op.startswith("j") and code[0][0] <= target(operands) < addr
        ]
        if fn == "mutate":
            assert edges == ["jmp"], (fn, edges, code)
        else:
            assert len(edges) == 1 and edges[0] in ("jb", "jc", "jnae"), (fn, edges, code)
            checks = [addr for addr, op, operands in code
                      if op in ("jae", "jnb", "jnc") and target(operands) > code[-1][0]]
            reads = [addr for addr, op, operands in code
                     if op in ("mov", "cmp") and re.search(r"\[[^]]*\*", operands)]
            assert len(checks) == len(reads) == 2 and checks[0] < reads[0] < checks[1] < reads[1], (fn, code)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--objdump", default=_objdump_cmd())
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    assert runner is not None, "requires a direct Linux runner"
    with TemporaryDirectory(prefix="qq-x64-index-loop-") as td:
        work = Path(td)
        source = work / "scan.qq"
        source.write_text(SOURCE)
        for compiler in (args.stage0, args.qq):
            out = subprocess.check_output([compiler, "run", "-t", "interp", source], timeout=20)
            assert out == NORMAL, (compiler, out)
        for release in (False, True):
            exe = work / "scan"
            receipt = work / "receipt.json"
            subprocess.run([args.qq, "build", *(["--release"] if release else []), "-t", TARGET,
                            "--verify-output", "--receipt", receipt, "-o", exe, source],
                           check=True, timeout=30)
            attestation = json.loads(receipt.read_text())
            assert (attestation["target"], attestation["release"], attestation["backend_verified"],
                    attestation["artifact_sha256"]) == (TARGET, release, True, sha256(exe.read_bytes()).hexdigest())
            low = high = b"qq trap 0x05\n"
            if release:
                low = b"qq trap 0x05 (bounds) at scan.qq:3\n"
                high = b"qq trap 0x05 (bounds) at scan.qq:8\n"
            for mode, status, stdout, stderr in (
                ("", 0, NORMAL, b""),
                ("equal", 0, b"3\n", b""),
                ("first", 1, b"", low),
                ("end", 1, b"", low),
                ("wrap", 1, b"", high),
            ):
                result = subprocess.run([*runner, exe, *([mode] if mode else [])], capture_output=True, timeout=10)
                assert (result.returncode, result.stdout, result.stderr) == (status, stdout, stderr), (mode, result)
            if release:
                check_shape(exe, args.objdump)
    subprocess.run([args.qq, "test", "-t", TARGET, "--verify-output",
                    "selfhost/src/verify_x64_decode_test.qq", "selfhost/src/verify_x64_loops_test.qq"],
                   cwd=ROOT, check=True, timeout=60)
    print("PASS x86-64 checked slice scans, wraparound trap, shifted bounds and tail offsets")


if __name__ == "__main__":
    main()
