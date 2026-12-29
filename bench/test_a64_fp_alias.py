#!/usr/bin/env python3
"""Check overlapping AArch64 frame reads and loop-carried dependencies."""
import argparse
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner

ROOT = Path(__file__).resolve().parents[1]
TARGET = "aarch64-linux"
SOURCE = """row(tag uint) uses io mem:
 b f64[17]
 for i..b.len: b[i]=1.0
 trust:
  p=((b.ptr as uint)|tag) as *f64
  c=&b[1]
  x=1.0
  for j..16: c[j]+=x*p[j]
 print_u(b[16] as uint)

matrix(tag uint,write_a bool) uses io mem:
 a f64[16]
 b f64[64]
 a[0]=1.0
 if write_a:
  a[1]=1.0
  b[1]=1.0
  b[16]=1.0
 else:
  for i..b.len: b[i]=1.0
 trust:
  pa=((a.ptr as uint)|(if write_a: tag else: 0)) as *f64
  pb=b.ptr
  c=if write_a: a.ptr else: (((pb as uint)+8)|tag) as *f64
  for k..4:
   x=pa[k]
   off=k*16
   for j..16: c[j]+=x*pb[off+j]
 print_u((if write_a: a[0] else: b[16]) as uint)

main() uses io mem:
 for tag in [0,0x0100000000000000]:
  row(tag)
  matrix(tag,false)
  matrix(tag,true)
"""
FRAME_PAIR = """read_pair(second *uint) uint uses mem:
 trust:
  first=((second as uint)-8) as *uint
  *first+*second

sum_pair(base uint) uint uses mem:
 items uint[2]
 items[0]=base+3
 items[1]=base+5
 total=read_pair(&items[1])
 total+items[1]

main() uses io mem:
 seed=str.parse_u64(arg(1)) !_: return
 print_u(sum_pair(seed))
"""



def check(qq, work):
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        raise RuntimeError("requires AArch64 Linux or qemu-aarch64")
    pair_samples = (0, 29, 0xffffffff)
    cases = (
        ("alias", SOURCE, (((), b"17\n17\n3\n" * 2),)),
        ("frame_pair", FRAME_PAIR, tuple(((str(seed),), f"{3 * seed + 13}\n".encode()) for seed in pair_samples)),
    )
    for name, program, checks in cases:
        source, exe = work / f"{name}.qq", work / name
        source.write_text(program, encoding="utf-8")
        for flags in ([], ["--release"]):
            subprocess.run([qq, "build", *flags, "--verify-output", "-t", TARGET, "-o", exe, source], check=True)
            for arguments, expected in checks:
                output = subprocess.check_output([*runner, exe, *arguments], timeout=10)
                if output != expected:
                    raise AssertionError((name, flags, arguments, expected, output))
    print("PASS AArch64 frame reads and overlapping loops")



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    with tempfile.TemporaryDirectory(prefix="qq_a64_fp_") as directory:
        check(parser.parse_args().qq.resolve(), Path(directory))
