#!/usr/bin/env python3
"""Check x86-64 forward copies, including distances shorter than a machine word."""
import argparse
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from direct_host import direct_runner
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-linux"
COUNTS = (0, 1, 2, 7, 8, 9, 15, 16, 17, 31, 32, 33, 47, 48, 49, 63, 64, 65, 95, 96, 97, 127, 128, 129)
GAPS = (0, 1, 5, 7, 8, 9, 15, 16, 17, 31, 32, 33, 65)
SOURCE = """\
import std/io
plain(dst []byte,src const []byte,lo,hi uint):
 for i in lo..hi: dst[i]=src[i]

offset(a []byte,d,s,lo,hi uint):
 for i in lo..hi: a[d+i]=a[i+s]

views(a []byte,d,s,lo,hi uint):
 dst=a[d..];src=a[s..]
 for i in lo..hi: dst[i]=src[i]

shifted(a []byte,d,lo,hi uint):
 for i in lo..hi: a[d+i]=a[i]

main() uses io:
 a byte[256];b byte[256]
 for j..256: b[j]=(j*197+29) as byte
 if args_len()>1:
  if arg(1)=="read": plain(a[..],b[..191],1,192)
  elif arg(1)=="write": plain(a[..191],b[..],1,192)
  elif arg(1)=="wrap": offset(a[..],~0,0,0,32)
  else: views(a[..],128,1,2,129)
  return
 plain(a[..],b[..],3,159)
 io.write_stdout(a[..] as str) !_: return
 for count in [COUNTS]:
  for gap in [GAPS]:
   for mode..5:
    for j..256: a[j]=b[j]
    if mode==0: offset(a[..],gap,0,3,3+count)
    elif mode==1: offset(a[..],0,gap,3,3+count)
    elif mode==2: views(a[..],gap,0,3,3+count)
    elif mode==3: views(a[..],0,gap,3,3+count)
    else: shifted(a[..],gap,3,3+count)
    io.write_stdout(a[..] as str) !_: return
 for j..256: a[j]=b[j]
 offset(a[..],~0,~0,3,1)
 offset(a[..],~0,0,1,128)
 io.write_stdout(a[..] as str) !_: return
"""


def expected():
    seed = bytes((i * 197 + 29) & 255 for i in range(256))
    result = bytearray(256)
    result[3:159] = seed[3:159]
    for count in COUNTS:
        for gap in GAPS:
            for mode in range(5):
                d, s = (0, gap) if mode in (1, 3) else (gap, 0)
                data = bytearray(seed)
                for i in range(3, 3 + count):
                    data[d + i] = data[s + i]
                result.extend(data)
    # Adding the maximum unsigned offset to indices starting at one wraps to zero.
    result.extend(seed[1:128] + seed[127:])
    return result


def check_setup(objdump, exe):
    asm = subprocess.check_output([objdump, "-d", "-M", "intel", exe], text=True, timeout=20)
    first = asm.split("Disassembly of section .text:", 1)[1].lower()
    body = re.split(r"\bretq?\b", first, maxsplit=1)[0]
    assert re.search(r"\bcmp\b", body), body
    assert not re.search(r"\bmov\s+(?:qword ptr )?\[rbp\s*[-+]", body), "copy range spilled to the frame"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--objdump", default=_objdump_cmd())
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    assert runner is not None, "x86-64 Linux runner required"
    with TemporaryDirectory(prefix="qq-x64-copy-") as td:
        src, exe = Path(td) / "copy.qq", Path(td) / "copy"
        source = SOURCE.replace("COUNTS", ",".join(map(str, COUNTS))).replace("GAPS", ",".join(map(str, GAPS)))
        src.write_text(source, encoding="utf-8")
        want = expected()
        for flags in ([], ["-g"], ["--release", "-g"], ["--release"]):
            subprocess.run([args.qq, "build", *flags, "-t", TARGET, "--verify-output", "-o", exe, src],
                           check=True, timeout=45)
            assert subprocess.check_output([*runner, exe], timeout=20) == want, flags
            for mode in ("read", "write", "wrap", "view"):
                p = subprocess.run([*runner, exe, mode], capture_output=True, timeout=10)
                assert p.returncode == 1 and not p.stdout and p.stderr.startswith(b"qq trap 0x05"), (flags, mode, p)
            if flags == ["--release"]:
                check_setup(args.objdump, exe)
    print("PASS x86-64 byte copy guards, overlap, index wrap and frame traffic")


if __name__ == "__main__":
    main()
