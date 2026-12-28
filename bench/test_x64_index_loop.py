#!/usr/bin/env python3
"""Check verified x86-64 slice scans, tail offsets and stack index stores."""
import argparse
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from direct_host import direct_runner
from validate_bins import _objdump_cmd
from verify_receipts import build_probe, replay_receipt

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-linux"
FIXED_STORE = ROOT / "bench/fixtures/x64_indexed_store.qq"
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
    asm = subprocess.check_output([objdump, "-d", "-M", "intel", exe], text=True, timeout=10)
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
    if len(funcs) != 3:
        raise ValueError(f"expected three scan functions, found {len(funcs)}")
    for fn, code in zip(("low", "high", "mutate"), funcs):
        edges = [
            op for addr, op, operands in code
            if op.startswith("j") and code[0][0] <= target(operands) < addr
        ]
        if fn == "mutate":
            if edges != ["jmp"]:
                raise ValueError(f"{fn} has unexpected loop edges {edges!r}")
        else:
            if len(edges) != 1 or edges[0] not in ("jb", "jc", "jnae"):
                raise ValueError(f"{fn} has unexpected loop edges {edges!r}")
            checks = [addr for addr, op, operands in code
                      if op in ("jae", "jnb", "jnc") and target(operands) > code[-1][0]]
            reads = [addr for addr, op, operands in code
                     if op in ("mov", "cmp") and re.search(r"\[[^]]*\*", operands)]
            if len(checks) != 2 or len(reads) != 2 or not checks[0] < reads[0] < checks[1] < reads[1]:
                raise ValueError(f"{fn} has unexpected bounds checks {checks!r} and reads {reads!r}")


def check_result(command, expected, settings):
    result = subprocess.run(command, cwd=ROOT, env=settings, capture_output=True, timeout=20)
    actual = result.returncode, result.stdout, result.stderr
    if actual != expected:
        raise ValueError(f"{command!r} expected {expected!r}, got {actual!r}")


def check_stores(qq, probe, work, runner, settings, objdump):
    # A sole constant call can remove the callee's bounds check. A second call
    # with a runtime index changes that proof, so keep the two builds separate.
    runtime = work / "runtime.qq"
    fixed = FIXED_STORE.read_text(encoding="utf-8")
    runtime.write_text(fixed.replace("store_at(1)", "store_at(args_len()-1)"), encoding="utf-8")
    for name, release, debug in (("dev", False, False), ("release", True, False), ("release-g", True, True)):
        exe = work / f"store-{name}"
        replay_receipt(qq, probe, TARGET, FIXED_STORE, exe, settings, release=release, debug=debug, cwd=ROOT)
        check_result([*runner, exe], (0, b"420\n", b""), settings)
        if release:
            sections = subprocess.check_output([objdump, "-h", exe], text=True, timeout=10)
            has_debug_line = any(line.split()[1:2] == [".debug_line"] for line in sections.splitlines())
            if has_debug_line != debug:
                raise ValueError(f"{name} index store .debug_line does not match its debug profile")

        exe = work / f"runtime-{name}"
        replay_receipt(qq, probe, TARGET, runtime, exe, settings, release=release, debug=debug, cwd=ROOT)
        for index, value in enumerate((42, 420, 4200, 42000)):
            check_result([*runner, exe, *(["x"] * index)], (0, f"{value}\n".encode(), b""), settings)
        trap = b"qq trap 0x05\n"
        if debug:
            trap = (b"qq trap 0x05 (bounds)\n  index 4 >= len 4\n"
                    b"  in store_at (runtime.qq:3)\n  in main (runtime.qq:7)\n")
        elif release:
            trap = b"qq trap 0x05 (bounds) at runtime.qq:3\n"
        check_result([*runner, exe, "x", "x", "x", "x"], (1, b"", trap), settings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--objdump", default=_objdump_cmd())
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT, test_driver=True)
    if runner is None:
        parser.error("requires a direct Linux runner")
    qq, stage0 = args.qq.resolve(), args.stage0.resolve()
    if qq.samefile(stage0):
        parser.error("pass distinct Stage 0 and Selfhost compilers")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with TemporaryDirectory(prefix="qq-x64-index-loop-") as td:
        work = Path(td).resolve()
        source = work / "scan.qq"
        source.write_text(SOURCE, encoding="utf-8")
        for compiler in (stage0, qq):
            check_result([compiler, "run", "-t", "interp", source], (0, NORMAL, b""), settings)
            check_result([compiler, "run", "-t", "interp", FIXED_STORE], (0, b"420\n", b""), settings)
        probe = build_probe(qq, ROOT, work, settings, direct=runner == ())
        check_stores(qq, probe, work, runner, settings, args.objdump)
        for release in (False, True):
            exe = work / ("scan-release" if release else "scan-dev")
            replay_receipt(qq, probe, TARGET, source, exe, settings, release=release, cwd=ROOT)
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
                check_result([*runner, exe, *([mode] if mode else [])], (status, stdout, stderr), settings)
            if release:
                check_shape(exe, args.objdump)
    subprocess.run([qq, "test", "-t", TARGET, "--verify-output",
                    "selfhost/src/verify_x64_decode_test.qq", "selfhost/src/verify_x64_loops_test.qq"],
                   cwd=ROOT, env=settings, check=True, timeout=60)
    print("PASS x86-64 slice scans, stack index stores and eight machine-code receipt replays")


if __name__ == "__main__":
    main()
