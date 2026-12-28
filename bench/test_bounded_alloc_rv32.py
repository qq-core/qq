#!/usr/bin/env python3
"""Run arena and fixed-capacity failure checks in an RV32 raw image."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import direct_runner, unique_fields
from emu_smoke import HAS_UNICORN, run_raw_rv32_kernel
from test_thumbv7em import VIRT
from verify_receipts import build_probe, check_receipt_schema, replay_counts

ROOT = Path(__file__).resolve().parents[1]
DIRECT = """import std/alloc
import board

struct Marker:

_counted(s const []Marker,calls *uint) const []Marker:
 *calls+=1
 s

_zero_sized(n uint) bool:
 if Marker.size!=0: return false
 storage Marker[2]=[Marker{},Marker{}]
 src Marker[2]=[Marker{},Marker{}]
 v=alloc.fixed(storage[..n])
 calls=0
 v.try_extend(_counted(src[..n],&calls)) !oom: return false
 if v.len!=n||v.slice().len!=n: return false
 v.try_extend(_counted(src[..0],&calls)) !oom: return false
 rejected=false
 v.try_extend(_counted(src[..1],&calls)) !oom: rejected=true
 if !rejected||v.len!=n||calls!=3: return false
 for i..n:
  if _=v.pop():
   if v.len!=n-i-1: return false
  else: return false
 if _=v.pop(): return false
 true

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

_empty(a *alloc.Arena) bool:
 if view=a.try_alloc(0,16): return view.len==0
 false

_fill_tail(a *alloc.Arena,p,n uint) bool:
 if tail=a.try_alloc(n,4):
  if tail.len!=n||((&tail[0]) as uint)!=p: return false
  tail[n-1]=0x46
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
 if !_empty(&a)||a.used!=mark: return 'e'
 if _=a.try_alloc(0,3): return 'l'
 if _=a.try_alloc(0,0): return 'v'
 if a.used!=mark: return 'u'
 if _=a.try_alloc(~0,1): return 'm'
 if a.used!=mark: return 'u'
 if _=a.try_alloc(1,3): return 'l'
 if a.used!=mark: return 'u'
 if _=a.try_alloc(1,0): return 'z'
 if a.used!=mark: return 'u'
 // The previous grant ends one byte past a 16-byte boundary.
 room=22-mark
 if _=a.try_alloc(room-2,4): return 'h'
 if a.used!=mark: return 'u'
 if !_fill_tail(&a,p+mark+3,room-3): return 't'
 if a.used!=22: return 's'
 if _=a.try_alloc(1): return 'o'
 if a.used!=22: return 'b'
 if !_empty(&a)||a.used!=22: return 'e'
 a.reset()
 if a.used!=0: return 'r'
 if !_aligned(&a,p,pad)||a.used!=mark: return 'r'
 '+'

_probe(n uint) byte:
 if n>2: return '?'
 if result=_fixed(n):
  if result!='+': return result
 else: return 'r'
 arena_result=_arena()
 if arena_result!='+': return arena_result
 if n==0: 'E' elif n==1: '+' else: 'O'

main() int uses mem mmio:
 board.init()
 for n..3: board.put(if _zero_sized(n): _probe(n) else: 'Z')
 board.put('\\n')
"""
DISPATCH = """import std/alloc
import board

_append(a *alloc.Arena,n uint,text const []byte) byte:
 b=alloc.buffer(a,n) !oom: return 'a'
 if b.data.len!=n||b.len!=0: return 'b'
 b.try_extend(text) !oom: return 'S'
 if b.slice()==text: '+' else: 'w'

_probe(n uint) byte:
 storage byte[5]=['.','.','.','.','.']
 a=alloc.arena(storage[..])
 result=_append(&a,n,"qq42")
 if n==3:
  if result=='S'&&a.used==3&&storage[..]==".....": return 'S'
  return 's'
 if result!='+'||a.used!=4: return 'p'
 rejected=false
 _=alloc.buffer(&a,2) !oom: rejected=true
 if !rejected||a.used!=4||storage[..]!="qq42.": return 'e'
 if _append(&a,1,"!")!='+'||a.used!=5: return 'r'
 if storage[..]=="qq42!": '+' else: 'w'

main() int uses mem mmio:
 board.init()
 for n .. 2: board.put(_probe(n+3))
 board.put('\\n')
"""


def boot(qemu, image, *, loader=None):
    if not qemu:
        return run_raw_rv32_kernel(image), b""
    cwd = image.parent if loader is not None else None
    emulator = Path(qemu).absolute() if cwd is not None else qemu
    kernel = image.name if cwd is not None else image
    cmd = [emulator, "-M", "virt", "-bios", "none", "-display", "none", "-monitor", "none",
           "-serial", "stdio", "-no-reboot", "-kernel", kernel]
    if loader is not None:
        cmd += ["-device", loader]
    result = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    return (result.stdout, result.returncode), result.stderr


def allocator_data(raw, indirect):
    # Use the fixture literals to find the code boundary independently of verified_instructions.
    if not indirect:
        return b"!C\0!\0"
    literals = b"qq42\0.....\0qq42.\0!\0qq42!\0"
    end = raw.rindex(literals) + len(literals)
    # Dispatch reserves one zeroed eight-byte vtable entry after alignment padding.
    return literals + bytes(-end % 8 + 8)


def check_case(compiler, probe, qemu, work, profile, name, program, expected, *, indirect):
    work.mkdir(parents=True)
    source, image, receipt = work / "allocator.qq", work / "kernel.raw", work / "receipt.json"
    (work / "board.qq").write_text(VIRT)
    # QEMU stops through the test finisher. Unicorn waits for main to return.
    source.write_text(program + (" board.done()\n" if qemu else "") + " 0\n")
    # The source stack checker requires a statically resolved call graph.
    stack_limit = [] if indirect else ["--stack-limit", "4096"]
    target = "riscv32-raw"
    cmd = [compiler, "build", f"--{profile}", "--freestanding", *stack_limit, "-t", target]
    subprocess.run([*cmd, "--verify-output", "--receipt", receipt, "-o", image, source],
                   cwd=ROOT, check=True, timeout=60)
    raw = image.read_bytes()
    report = json.loads(receipt.read_text(), object_pairs_hook=unique_fields)
    check_receipt_schema(report, image, target, True)
    calls = report["verified_indirect_calls"]
    if (report["release"] is not (profile == "release") or report["reachable_extern_count"]
            or report["verified_syscalls"] or bool(calls) != indirect):
        raise AssertionError(report)
    replay_counts(probe, target, image, report, raw_data=allocator_data(raw, indirect))
    plain = work / "plain.raw"
    subprocess.run([*cmd, "-o", plain, source], cwd=ROOT, check=True, timeout=60)
    if plain.read_bytes() != raw:
        raise AssertionError(f"{profile} {name} verification changed the RV32 image")
    runner = "QEMU virt" if qemu else "Unicorn"
    actual, stderr = boot(qemu, image)
    if actual != (expected, 0):
        raise AssertionError(f"{runner} {profile} {name} allocator output {actual!r} {stderr!r}")
    print(f"PASS RV32 {runner} {profile} {name} allocator boundaries "
          f"({len(raw)} bytes, {calls} verified indirect calls)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-emu", action="store_true", help="fail if neither QEMU nor Unicorn is available")
    parser.add_argument("--require-qemu", action="store_true", help="require a full-system QEMU virt boot")
    args = parser.parse_args()
    if not __debug__:
        parser.error("receipt checks require Python assertions")
    qemu = shutil.which("qemu-system-riscv32")
    if args.require_qemu and not qemu:
        parser.error("qemu-system-riscv32 is required")
    if not qemu and not HAS_UNICORN:
        if args.require_emu:
            parser.error("RV32 QEMU or Unicorn is required")
        print("SKIP RV32 QEMU and Unicorn are unavailable")
        return 0

    compiler = args.qq.resolve()
    os.environ["QQ_STD"] = str(ROOT / "std")
    with tempfile.TemporaryDirectory(prefix="qq_bounded_alloc_rv32_") as name:
        tmp = Path(name).resolve()
        direct = direct_runner("x86_64-linux", ROOT) == ()
        probe = build_probe(compiler, ROOT, tmp, os.environ, direct=direct)
        for profile in ("debug", "release"):
            work = tmp / profile
            check_case(compiler, probe, qemu, work / "direct", profile, "direct", DIRECT, b"E+O\n", indirect=False)
            check_case(compiler, probe, qemu, work / "dispatch", profile, "dispatch", DISPATCH, b"S+\n", indirect=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
