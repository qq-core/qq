#!/usr/bin/env python3
"""Check packed loads through fixed-width byte slices and guard fallbacks."""
import argparse
from pathlib import Path
import re
import tempfile

from direct_host import direct_runner
from test_x64_checked_byte_load import ROOT, U64_MAX, pack, run
from validate_bins import _objdump_cmd

TARGET = "x86_64-linux"
DATA = b"0\xc3\xa8AZp019Ywq"
BREAK = " |\n  "
SOURCE = f"""
import std/str

word(s str,i uint) uint:
 ({pack("s", "i+{}", 8).replace(" | ", BREAK)})

network(s const []byte,i uint) uint:
 ({pack("s", "i+{}", 4, big=True).replace(" | ", BREAK)})

little(s str,p uint) uint:
 n=s.len
 if p>=n: return 0
 if n-p>=8: return word(s[p..p+8],0)
 0

big(s const []byte,p uint) uint:
 if p>=s.len: return 0
 if s.len-p>=4: return network(s[p..4+p],0)
 0

computed(p uint,s const []byte) uint:
 if p>1||s.len<6: return 0
 network(s[p+1..(1+p)+4],0)

advance(p *uint) uint:
 *p+=1
 *p-1

main() int uses io:
 mode=arg(1)
 s=arg(2)
 p=str.parse_u64(arg(3)) !_: return 2
 if mode=="little": print_u(little(s,p))
 elif mode=="big": print_u(big(s as const []byte,p))
 elif mode=="computed": print_u(computed(p,s as const []byte))
 elif mode=="raw": print_u(word(s[p..p+8],0))
 elif p>=s.len: return 3
 elif s.len-p<8: return 4
 elif mode=="short": print_u(word(s[p..p+4],0))
 elif mode=="offset": print_u(word(s[p..p+8],1))
 else:
  print_u(word(s[p..p+8],advance(&p)))
  print_u(p)
 0
"""


def check_load(binary, tool, name, size):
    select = "--disassemble-symbols" if Path(tool).name.startswith("llvm-objdump") else "--disassemble"
    asm = run([tool, "-d", "-M", "intel", f"{select}={name}", binary]).stdout.decode()
    load = rf"\bmov\s+\w+,\s*{size}\s+ptr\s*\[r\w+\s*\+\s*(?:1\s*\*\s*)?r\w+(?:\*1)?(?:\+0x0)?\]"
    direct = re.search(load, asm, re.I)
    assert direct, f"missing direct indexed load in {name}\n{asm}"
    block = re.split(r"\bj\w+\s+[^\n]*", asm[:direct.start()])[-1]
    assert not re.search(r"\bmov\s+qword ptr\s*\[rbp", block, re.I), f"materialized slice in {name}\n{asm}"


def check(qq, runner, tool, root):
    source = root / "word.qq"
    source.write_text(SOURCE, encoding="utf-8")
    modes = (("dev", []), ("release", ["--release"]),
             ("debug", ["--release", "-g"]), ("profile", ["--release", "--profile"]))
    for mode, flags in modes:
        binary = root / mode
        args = [qq, "build", "--verify-output", "-t", TARGET, *flags, "-o", binary, source]
        result = run(args, check=False)
        assert result.returncode == 0, result.stderr
        for order, width in (("little", 8), ("big", 4)):
            for p in (*range(len(DATA) + 1), U64_MAX):
                data = DATA[p:p + width]
                value = int.from_bytes(data, order) if len(data) == width else 0
                got = run([*runner, binary, order, DATA, str(p)])
                assert (got.stdout, got.stderr) == (f"{value}\n".encode(), b""), (mode, order, p, got)
        for p in range(3):
            value = int.from_bytes(DATA[p + 1:p + 5], "big") if p <= 1 else 0
            got = run([*runner, binary, "computed", DATA, str(p)])
            if (got.stdout, got.stderr) != (f"{value}\n".encode(), b""):
                raise AssertionError((mode, p, value, got))
        for kind, p in (("short", 0), ("offset", 0), ("raw", len(DATA) - 7), ("raw", U64_MAX)):
            got = run([*runner, binary, kind, DATA, str(p)], check=False)
            assert got.returncode == 1 and not got.stdout and b"qq trap 0x05" in got.stderr, (kind, p, got)
        got = run([*runner, binary, "effect", DATA, "0"])
        assert got.stdout == f"{int.from_bytes(DATA[:8], 'little')}\n1\n".encode(), got
        if mode == "profile":
            check_load(binary, tool, "little", "qword")
            check_load(binary, tool, "big", "dword")
    print("PASS x86-64 slice word loads, byte order, effects, short and wrapping ranges")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--objdump", default=_objdump_cmd())
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    assert runner is not None, "requires an x86-64 Linux runner"
    with tempfile.TemporaryDirectory(prefix="qq_x64_slice_word_") as tmp:
        check(args.qq.resolve(), runner, args.objdump, Path(tmp))


if __name__ == "__main__":
    main()
