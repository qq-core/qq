#!/usr/bin/env python3
"""Run arena and fixed-capacity failure checks in an RV32 raw image."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from emu_smoke import HAS_UNICORN, run_raw_rv32_kernel
from test_thumbv7em import VIRT

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """import std/alloc
import board

_fixed(n uint) byte:
 data byte[2]=[0x36,0x37]
 v=alloc.fixed(data)
 v.try_push('!') !oom: return 'p'
 src byte[2]=[0x43,0x44]
 rejected=false
 v.try_extend(src[..n]) !oom: rejected=true
 if n==1:
  if rejected||v.len!=2||v.slice()!="!C": return 'v'
  rejected=false
  v.try_push('X') !oom: rejected=true
  if !rejected||v.len!=2||v.slice()!="!C": return 'f'
 else:
  if rejected!=(n==2)||v.len!=1||v.slice()!="!"||v.data[1]!=0x37: return 'c'
  if n==0: v.try_reserve(1) !oom: return 'r'
 mark=v.len
 rejected=false
 v.try_reserve(~0) !oom: rejected=true
 if rejected&&v.len==mark: '+' else: 'r'

_aligned(a *alloc.Arena,p,pad uint) bool:
 if block=a.try_alloc(1,16):
  if block.len!=1||((&block[0]) as uint)!=p+pad: return false
  block[0]=0x71
  true
 else: false

_fill_tail(a *alloc.Arena,n uint) bool:
 if tail=a.try_alloc(n):
  tail[tail.len-1]=0x46
  true
 else: false

_arena() byte:
 storage byte[24]
 p=(&storage[1]) as uint
 pad=(16-(p&15))&15
 a=alloc.arena(storage[1..23])
 if !_aligned(&a,p,pad): return 'a'
 if a.used!=pad+1: return 'u'
 mark=a.used
 if _=a.try_alloc(~0,1): return 'm'
 if a.used!=mark: return 'u'
 if _=a.try_alloc(1,3): return 'l'
 if a.used!=mark: return 'u'
 if _=a.try_alloc(1,0): return 'z'
 if a.used!=mark: return 'u'
 if !_fill_tail(&a,22-mark): return 't'
 if a.used!=22: return 's'
 if _=a.try_alloc(1): return 'o'
 if a.used!=22: return 'b'
 '+'

_probe(n uint) byte:
 if n>2: return '?'
 if result=_fixed(n):
  if result!='+': return result
 else: return 'r'
 if _arena()!='+': return 'a'
 if n==0: 'E' elif n==1: '+' else: 'O'

main() int uses mem mmio:
 board.init()
 for n..3: board.put(_probe(n))
 board.put('\\n')
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-emu", action="store_true", help="fail if neither QEMU nor Unicorn is available")
    parser.add_argument("--require-qemu", action="store_true", help="require a full-system QEMU virt boot")
    args = parser.parse_args()
    qemu = shutil.which("qemu-system-riscv32")
    if args.require_qemu and not qemu:
        parser.error("qemu-system-riscv32 is required")
    if not qemu and not HAS_UNICORN:
        if args.require_emu:
            parser.error("RV32 QEMU or Unicorn is required")
        print("SKIP RV32 QEMU and Unicorn are unavailable")
        return 0

    compiler = args.qq.resolve()
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), PYTHONOPTIMIZE="0")
    runner = "QEMU virt" if qemu else "Unicorn"
    with tempfile.TemporaryDirectory(prefix="qq_bounded_alloc_rv32_") as temp:
        work = Path(temp)
        source = work / "allocator.qq"
        (work / "board.qq").write_text(VIRT)
        # QEMU stops through the test finisher. Unicorn waits for main to return.
        source.write_text(PROGRAM + (" board.done()\n" if qemu else "") + " 0\n")
        for profile in ("debug", "release"):
            image, receipt = work / f"kernel-{profile}.raw", work / f"receipt-{profile}.json"
            subprocess.run(
                [compiler, "build", f"--{profile}", "--freestanding", "--stack-limit", "4096",
                 "-t", "riscv32-raw", "--verify-output", "--receipt", receipt, "-o", image, source],
                cwd=ROOT, env=env, check=True, timeout=60,
            )
            raw = image.read_bytes()
            report = json.loads(receipt.read_text())
            if (report["target"] != "riscv32-raw" or report["release"] is not (profile == "release")
                    or report["backend_verified"] is not True
                    or report["reachable_extern_count"] != 0 or report["verified_syscalls"] != 0
                    or report["verified_indirect_calls"] != 0 or report["verified_instructions"] <= 0
                    or report["artifact_bytes"] != len(raw)
                    or report["artifact_sha256"] != hashlib.sha256(raw).hexdigest()):
                raise AssertionError(report)
            stderr = b""
            if qemu:
                boot = subprocess.run(
                    [qemu, "-M", "virt", "-bios", "none", "-display", "none", "-monitor", "none",
                     "-serial", "stdio", "-no-reboot", "-kernel", image],
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                )
                actual, stderr = (boot.stdout, boot.returncode), boot.stderr
            else:
                actual = run_raw_rv32_kernel(image)
            if actual != (b"E+O\n", 0):
                raise AssertionError(f"{runner} {profile} allocator boundary output {actual!r} {stderr!r}")
            print(f"PASS RV32 {runner} {profile} arena alignment, atomic failure and fixed-vector limits "
                  f"({len(raw)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
