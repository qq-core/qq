#!/usr/bin/env python3
"""Run arena and fixed-capacity failure checks in an RV32 raw image."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from emu_smoke import HAS_UNICORN, run_raw_rv32_kernel

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """import std/alloc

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

_put(b byte) uses mem mmio:
 while (load(0x10000005 as const *byte)&0x20)==0: asm_u32(0x13)
 store(0x10000000 as *byte,b)

main() int uses mem mmio:
 for n..3: _put(_probe(n))
 _put('\\n')
 0
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    if args.require_emu and not HAS_UNICORN:
        parser.error("RV32 Unicorn is required")
    if not HAS_UNICORN:
        print("SKIP RV32 Unicorn is unavailable")
        return 0

    compiler = args.qq.resolve()
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), PYTHONOPTIMIZE="0")
    with tempfile.TemporaryDirectory(prefix="qq_bounded_alloc_rv32_") as temp:
        work = Path(temp)
        source, image, receipt = work / "allocator.qq", work / "kernel.raw", work / "receipt.json"
        source.write_text(PROGRAM)
        subprocess.run(
            [compiler, "build", "--release", "--freestanding", "--stack-limit", "4096",
             "-t", "riscv32-raw", "--verify-output", "--receipt", receipt, "-o", image, source],
            cwd=ROOT, env=env, check=True, timeout=60,
        )
        raw = image.read_bytes()
        report = json.loads(receipt.read_text())
        if (report["target"] != "riscv32-raw" or report["release"] is not True
                or report["backend_verified"] is not True
                or report["reachable_extern_count"] != 0 or report["verified_syscalls"] != 0
                or report["verified_indirect_calls"] != 0 or report["verified_instructions"] <= 0
                or report["artifact_bytes"] != len(raw)
                or report["artifact_sha256"] != hashlib.sha256(raw).hexdigest()):
            raise AssertionError(report)
        actual = run_raw_rv32_kernel(image)
        if actual != (b"E+O\n", 0):
            raise AssertionError(f"allocator boundary output {actual!r}")
        print(f"PASS RV32 raw arena alignment, atomic failure and fixed-vector limits ({len(raw)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
