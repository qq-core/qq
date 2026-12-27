#!/usr/bin/env python3
"""A replacement SDK must control parsing and container method results."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner

ROOT = Path(__file__).resolve().parents[1]
STR = """parse_u64(s str) uint!badint: s.len
parse_i64_strict(s str) int!badint:
 s.len>8 else badint
 -1
struct Buf: ptr *byte,len,cap uint
Buf.push_byte(b byte): len=0
Buf.as_str() str: "xy"
"""
VEC = """struct Vec<T>: ptr *T,len,cap uint
Vec<T>.get(i uint) T: self[len-1-i]
Vec<T>.set(i uint,v T): self[len-1-i]=v
Vec<T>.pop() ?T: none
Vec<T>.at(i uint) ?const *T: none
Vec<T>.push(x T): len=0
"""
SOURCE = """import std/str
import std/vec
size(s str) uint!badint: str.parse_u64(s)?
main() int uses io:
 s=arg(1)
 n=size(s) !_: return 1
 if n!=s.len: return 2
 i=str.parse_i64_strict(s) !_: -7
 if i!= -7: return 3
 data uint[4]=[7,41,0,0]
 v=trust {vec.Vec<uint>{data.ptr 2 4}}
 if v.get(0)!=41: return 4
 v.set(0,5)
 if data[1]!=5: return 5
 if v.pop() as item: return 6
 if v.at(0) as p: return 7
 v.push(44)
 if v.len!=0: return 8
 a byte[4]
 b=trust {str.Buf{a.ptr 0 4}}
 b.push_byte(42)
 if b.len!=0||b.as_str()!="xy": return 9
 0
"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--compiler", type=Path, default=ROOT / "bin" / "qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-std-dispatch-") as tmp:
        root = Path(tmp)
        sdk = root / "std"
        sdk.mkdir()
        (sdk / "str.qq").write_text(STR)
        (sdk / "vec.qq").write_text(VEC)
        source = root / "main.qq"
        source.write_text(SOURCE)
        for target in ("x86_64-linux", "aarch64-linux"):
            exe = root / target
            subprocess.run([args.compiler, "build", "--release", "-t", target, "--verify-output", "-o", exe, source],
                           env=dict(os.environ, QQ_STD=str(sdk), QQ_NO_CACHE="1"), check=True)
            runner = direct_runner(target, ROOT)
            if runner is None:
                print(f"SKIP {target} execution (no runner)")
                continue
            for digits in ("123", "12345678"):
                subprocess.run([*runner, exe, digits], check=True)
            print(f"PASS {target} SDK calls")


if __name__ == "__main__":
    main()
