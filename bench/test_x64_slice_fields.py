#!/usr/bin/env python3
"""Check split slice parameters and the fallback for computed slice bases."""

import argparse
from pathlib import Path
import re
import subprocess
import tempfile

from direct_host import direct_runner
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-linux"
SOURCE = """\
window(s const []byte,i uint) uint:
 if i>s.len||s.len-i<3: return 257
 (s[i] as uint)+(s[i+1] as uint)+(s[i+2] as uint)

span(s const []byte) uint: s.len
address(s const []byte) const *byte uses mem: s.ptr

pick(s const []byte,n *uint) const []byte:
 *n+=1
 s[1..]

change(s,t const []byte) uint:
 n=s.len
 s=t
 11*n+s.len

main() uses io mem:
 a byte[17]
 for i..a.len: a[i]=(i*i+17) as byte
 if args_len()>1 {print_u(a[..][span(a[..])] as uint);return}
 for k..18:
  s=a[..k]
  print_u(span(s))
  print_u((address(s)==a.ptr) as uint)
  print_u(change(s,a[k..]))
  for i..19: print_u(window(s,i))
  print_u(window(s,0xffffffffffffffff))
 n=0
 print_u(pick(a[..],&n).len)
 print_u((pick(a[..],&n).ptr==a[1..].ptr) as uint)
 print_u(n)
"""


def expected():
    data = bytes((i * i + 17) & 255 for i in range(17))
    for k in range(18):
        yield k
        yield 1
        yield 11 * k + 17 - k
        for i in range(19):
            yield sum(data[i:i + 3]) if i + 3 <= k else 257
        yield 257
    yield 16
    yield 1
    yield 2


def check(qq, objdump, tmp):
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        print("SKIP x86-64 slice fields require a Linux x86-64 runner")
        return
    src = tmp / "fields.qq"
    src.write_text(SOURCE)
    exe = tmp / "fields"
    want = list(expected())
    for flags in ([], ["--release"], ["--release", "--profile"]):
        subprocess.run([qq, "build", "--verify-output", "-t", TARGET, *flags, "-o", exe, src], check=True, timeout=45)
        got = subprocess.check_output([*runner, exe], timeout=20)
        assert list(map(int, got.split())) == want, flags
        trap = subprocess.run([*runner, exe, "bounds"], capture_output=True, timeout=20)
        assert trap.returncode == 1 and not trap.stdout and b"qq trap 0x05" in trap.stderr, trap
    asm = subprocess.check_output([objdump, "-d", "-M", "intel", exe], text=True, timeout=30)
    for name in ("window", "span", "address"):
        body = asm.split(f"<{name}>:\n", 1)[1].split("\n\n", 1)[0]
        assert not re.search(r"\bptr\s*\[(?:rbp|rsp)\b", body, re.I), f"{name} rebuilt the slice in the frame\n{body}"
    print(f"PASS x86-64 slice fields, {len(want)} values and a bounds trap per mode")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--objdump", default=_objdump_cmd())
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-x64-slice-") as folder:
        check(args.qq.resolve(), args.objdump, Path(folder))
