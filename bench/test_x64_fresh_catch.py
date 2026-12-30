#!/usr/bin/env python3
"""Check x86-64 catch results, aggregate initialization and cleanup."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile

if __package__:
    from .direct_host import verified_artifact
else:
    from direct_host import verified_artifact

ROOT = Path(__file__).resolve().parents[1]
SOURCE = r'''
struct Packet:
 head uint
 middle uint[8]
 tail uint

make(mode uint) Packet!missing:
 if mode == 0: return Packet{head=13 middle=[11,17,23,29,31,37,41,43] tail=47}
 if mode == 1: return Packet{head=59}
 fail missing

repeat() uint:
 total = 0
 exits = 0
 defer assert(exits == 123)
 for mode..3:
  defer exits = exits * 10 + mode + 1
  p = make(mode) !_: return total
  if mode == 0:
   assert(p.head == 13 && p.middle[3] == 29 && p.tail == 47)
  else:
   assert(p.head == 59 && p.middle[3] == 0 && p.tail == 0)
  total += p.head + p.middle[3] + p.tail
 total

replace(old const *Packet, ok bool) Packet!missing:
 if !ok: fail missing
 Packet{head=old.head+1 tail=old.tail+1}

reassign(ok bool) uint:
 p = Packet{head=41 tail=42}
 p = replace(&p, ok) !_: return p.head + p.tail
 p.head + p.tail

forward(mode uint) Packet!missing: make(mode)?

fallback(mode uint) Packet!alternate:
 if mode > 2: fail alternate
 Packet{head=29}

rescue(mode uint) Packet!alternate:
 p = forward(mode) !_: return fallback(mode)?
 p

translate(mode uint) Packet!alternate:
 p = make(mode) !_: fail alternate
 p

joined(mode uint) uint:
 p = make(mode) !_: Packet{head=67}
 p.head

mut trace uint = 0
struct Handle:
 n uint
 words uint[8]
Handle.close() uses state: trace = trace * 10 + n

open_handle(ok bool) Handle!missing:
 if !ok: fail missing
 Handle{n=3}

cleanup(ok bool) uint uses state:
 use prior = Handle{n=1}
 defer: trace = trace * 10 + 2
 p = open_handle(ok) !_: return 7
 p.n

probe(m uint) uint!late|short|missing:
 if m==1: fail short
 if m==2: fail late
 if m==3: fail missing
 37

select_code(m uint) uint:
 probe(m) catch {short|late: 41 missing: 53}

clear(n *uint):
 *n+=1
 _=probe(3)

grouped(m uint,n *uint) uint!missing:
 defer clear(n)
 probe(m) catch {short|late as tag: {defer clear(n);tag.len}}?

main() int uses io state:
 for m,want in [37,5,4,71]:
  n=0
  assert(select_code(m)==(if m==0: 37 elif m==3: 53 else: 41))
  result=grouped(m,&n) catch {missing: 71}
  assert(result==want&&n==(if m==1||m==2: 2 else: 1))
 assert(repeat() == 148)
 assert(reassign(false) == 83 && reassign(true) == 85)
 a = rescue(0) !_: Packet{head=97}
 b = rescue(2) !_: Packet{head=97}
 c = rescue(3) !alternate: Packet{head=99}
 d = translate(0) !_: Packet{head=97}
 e = translate(3) !alternate: Packet{head=101}
 assert(a.head == 13 && b.head == 29 && c.head == 99 && d.head == 13 && e.head == 101)
 assert(joined(2) == 67)
 assert(cleanup(false) == 7 && trace == 21)
 trace = 0
 assert(cleanup(true) == 3 && trace == 321)
 puts("catch results and cleanup agree")
 0
'''
EXPECTED = b"catch results and cleanup agree\n"


def check_shape(objdump: str, exe: Path) -> None:
    asm = subprocess.check_output([objdump, "-d", "--no-show-raw-insn", exe],
                                  text=True, timeout=10)
    parts = re.split(r"^[0-9a-f]+ <([^>]+)>:\s*$", asm, flags=re.M)
    functions = dict(zip(parts[1::2], parts[2::2]))
    # A scalar catch needs neither a saved error tag nor a saved result across its tag comparisons.
    stores = re.findall(r"\bmov\w*\s+%[er][ad]x,\s*[-\w]*\(%r[bs]p\)", functions["select_code"])
    if stores:
        raise AssertionError(("select_code frame stores", stores))
    # Cleared record widths are loaded into ECX for the runtime clear.
    for caller, callee, size, want in (
        ("repeat", "make", 80, 0),
        ("rescue", "forward", 80, 0),
        ("translate", "make", 80, 0),
        ("joined", "make", 80, 1),
        ("reassign", "replace", 80, 2),
        ("cleanup", "open_handle", 72, 1),
    ):
        start, found, _ = functions[caller].partition(f"<{callee}>")
        if not found:
            raise AssertionError((caller, callee, "call missing"))
        count = len(re.findall(rf"\bmovl?\s+\$(?:{size}|{size:#x}),\s*%ecx\b", start))
        if count != want:
            raise AssertionError((caller, count, want))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = ap.parse_args()
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        print("SKIP: x86-64 Linux execution required")
        return 0
    objdump = shutil.which("objdump") or shutil.which("llvm-objdump")
    if objdump is None:
        ap.error("objdump or llvm-objdump is required")
    env = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq_x64_fresh_catch_") as temp:
        p = Path(temp)
        src = p / "catch.qq"
        src.write_text(SOURCE)
        for flags in ([], ["--release"]):
            exe, receipt = p / "catch", p / "receipt.json"
            subprocess.run([args.qq.resolve(), "build", "-t", "x86_64-linux", "-g",
                            "--strict-borrows", "--verify-output", "--receipt", receipt,
                            *flags, "-o", exe, src], cwd=ROOT, env=env, check=True, timeout=60)
            verified_artifact(receipt.read_bytes(), exe, "x86_64-linux", "--release" in flags)
            output = subprocess.check_output([exe], timeout=10)
            if output != EXPECTED:
                raise AssertionError(output)
            check_shape(objdump, exe)
    print("PASS x86-64 fresh catch results, cleanup and code shape")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
