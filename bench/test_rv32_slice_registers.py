#!/usr/bin/env python3
"""Check that RV32 leaf allocation preserves values across 64-bit scratch operations."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import verified_artifact
from test_rv32_raw_entry import WFI, observe, raw_emulator

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """\
_slice(xs const []word, keep, low, high, pick word) word:
 part=xs[low..high]
 keep+part[pick]

_checked(xs const []word, keep, idx word) word:
 v=xs?[idx] else return keep
 keep+v

_whole(xs const []word, keep, pick word) word:
 part=xs[..]
 keep+part[pick]

struct Record: wide uint, keep word
struct Optional: wide ?uint, keep word
packed struct Packed: left byte, wide ?uint, right byte
enum Choice: Value(uint,word), Empty

_record(keep,input word) Record: Record{wide=input,keep}

_array(keep,input word) uint[2]: [input,keep]

_choice(keep,input word) Choice: Choice.Value(input,keep)

_optional(keep,input word) Optional: Optional{wide=input,keep}

_packed(row *Packed,keep,input word) word:
 row.wide=input
 keep

_get_record() word:
 out=_record(40,2)
 out.keep+(out.wide as word)

_get_array() word:
 out=_array(40,2)
 (out[0]+out[1]) as word

_get_choice() word:
 match _choice(40,2):
  Choice.Value(wide,keep): keep+(wide as word)
  Choice.Empty: 77

_get_optional() word:
 out=_optional(40,2)
 out.keep+((out.wide ?? 0) as word)

_get_packed() word:
 out=Packed{left=4 wide=none right=8}
 keep=_packed(&out,28,2)
 keep+(out.left as word)+(out.right as word)+((out.wide ?? 0) as word)

_pair(i,j uint) word:
 a word[4]
 b word[4]
 a[i]=2
 b[j]=40
 a[i]+b[j]

_forward(j uint) word: _pair(1,j)

_copy_sum(dst *word,src const *word) word:
 *dst=*src+3
 *dst

_named(i,j uint) word:
 a word[3]=[37,8,16]
 b word[3]
 if i>=j: return 2
 _copy_sum(src=&a[i],dst=&b[j])

_lookup(n int) ?int:
 if n<0: return none
 if n==0: return 40
 _lookup(n-1)

main() word:
 a word[4]=[1,2,3,4]
"""
CASES = (
    ("bounded slice", "_slice(a[..],40,1,4,0)", 42),
    ("checked index", "_checked(a[..],50,2)", 53),
    ("whole slice", "_whole(a[..],60,0)", 61),
    ("struct field", "_get_record()", 42),
    ("array elements", "_get_array()", 42),
    ("tagged payload", "_get_choice()", 42),
    ("optional field", "_get_optional()", 42),
    ("packed optional assignment", "_get_packed()", 42),
    ("two caller ranges", "_pair(1,2)+_pair(3,0)", 84),
    ("forwarded caller range", "_pair(0,1)+_forward(3)", 84),
    ("named indexed arguments", "_named(0,2)+_named(2,0)", 42),
    ("recursive and indexed calls", "_pair(1,2)+((_lookup(6)??0) as word)", 82),
    ("recursive and forwarded calls", "((_lookup(6)??0) as word)+_pair(0,1)+_forward(3)", 124),
    ("recursive optional value", "((_lookup(6)??0)+(_lookup(-1)??(a[1] as int))) as word", 42),
)


def check(compiler, emulator, work):
    source, image, receipt = (work / name for name in ("scratch.qq", "scratch.bin", "scratch.json"))
    failed = []
    for profile in ("debug", "release"):
        build = [compiler, "build", f"--{profile}", "--strict-borrows", "--freestanding", "--verify-output",
                 "-t", "riscv32-raw", "--receipt", receipt, "-o", image, source]
        for name, expr, expected in CASES:
            source.write_text(f"{PROGRAM} {expr}\n")
            subprocess.run(build, check=True, timeout=30)
            verified_artifact(receipt.read_bytes(), image, "riscv32-raw", profile == "release")
            if emulator:
                _, op, regs = observe(emulator, image, work, 0, False)
                actual = regs["a0"]
                if (op, actual) != (WFI, expected):
                    failed.append(f"{profile} {name}: expected {expected}, got {actual} at {op:#x}")
                    continue
            print(f"PASS {profile} {name}")
    if failed:
        raise SystemExit("\n".join(failed))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    emulator = raw_emulator(parser, args.require_emu)
    os.environ["QQ_STD"] = str(ROOT / "std")
    with tempfile.TemporaryDirectory(prefix="qq-rv32-scratch-") as work:
        check(args.qq.resolve(), emulator, Path(work).resolve())


if __name__ == "__main__":
    main()
