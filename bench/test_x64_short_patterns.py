#!/usr/bin/env python3
"""Check direct x86-64 string patterns across length, prefix and suffix mismatches."""
import argparse
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from direct_host import direct_runner
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-linux"
TEXT = b"abcdefghijklmnop"
KEYS = [TEXT[:n] for n in range(17)] + [b"abcd\xff\xfe\xfd\xfc", TEXT[:-1] + b"q"]
SOURCE = """\
import std/io
NAMED="abcdefghijklmnop"
enum Pick: One(x uint), Both(a uint,b uint), Empty

nested(s,t str,e Pick,p *uint) uint:
 match s:
  "abc"|NAMED:
   diff=(s!="abc") as uint
   defer {if t=="ok"&&s!="xyz": *p+=1}
   match e:
    One(x)|Both(_,x): return match t {"ok"|"abcdefghi": x+diff, _: 21}
    Empty: return 22
  "abcdefghijklmnoq": return 23
  _: return 24

once(s str,p *uint) str:
 *p+=1
 s

main() int uses io alloc:
 for i in 1..args_len():
  s=arg(i)
  n=0
  a=nested(s,"ok",Pick.Both(99,8),&n)
  b=nested(s,"abcdefghi",Pick.One(7),&n)
  c=match once(s,&n) {"abcdefghijklmnopq": 9, "": 2, _: 0}
  io.println(f"{classify(s)} {a} {b} {c} {n}")
 0
"""


def fixture():
    arms = []
    inputs = set(KEYS + [TEXT + b"q"])
    for i, key in enumerate(KEYS):
        literal = '"' + "".join(f"\\x{x:02x}" for x in key) + '"'
        arms.append(f"  {literal}: return {i + 1}")
        for j in range(len(key)):
            inputs.add(key[:j] + bytes([key[j] ^ 128]) + key[j + 1:])
    program = SOURCE + "\nclassify(s str) uint:\n match s:\n" + "\n".join(arms) + "\n  _: return 0\n"
    expected = []
    for key in sorted(inputs):
        tag = KEYS.index(key) + 1 if key in KEYS else 0
        hit = key in (b"abc", TEXT)
        default = 23 if key == KEYS[-1] else 24
        other = 9 if key == TEXT + b"q" else 2 if not key else 0
        diff = int(key != b"abc")
        expected.append(f"{tag} {8 + diff if hit else default} {7 + diff if hit else default} {other} {1 + hit}")
    return program, sorted(inputs), expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--objdump", default=_objdump_cmd())
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        parser.error("requires native x86-64 Linux or Blink")
    program, inputs, expected = fixture()
    with TemporaryDirectory(prefix="qq-short-patterns-") as td:
        src, exe = Path(td) / "patterns.qq", Path(td) / "patterns"
        src.write_text(program, encoding="utf-8")
        for mode in ([], ["--release"]):
            subprocess.run([args.qq, "build", "-t", TARGET, "--verify-output", "-g", *mode, "-o", exe, src],
                           check=True, timeout=60)
            result = subprocess.run([*runner, exe, *inputs], capture_output=True, check=True, timeout=60)
            assert result.stdout.decode().splitlines() == expected and not result.stderr, mode
        code = subprocess.check_output([args.objdump, "-d", exe], text=True, timeout=60)
        body = code.split("<classify>:\n", 1)[1].split("\n\n", 1)[0]
        assert not re.search(r"\bcallq?\b", body), "short literal patterns still call the runtime"
    print(f"PASS x86-64 short patterns, nested bindings and cleanup ({len(inputs)} inputs per mode)")


if __name__ == "__main__":
    main()
