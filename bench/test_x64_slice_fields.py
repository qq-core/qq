#!/usr/bin/env python3
"""Check scalar descriptor reads and the fallback for computed slice bases."""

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

struct ViewCursor:
 gap byte[137]
 text str
 data bytes
 words const []word
 pos uint

ViewCursor.skip() uses panic:
 while pos<text.len&&text[pos] in ' ','\\t': pos++

ViewCursor.byte_view(p const *byte) uint uses mem:
 data.len+(if data.ptr==p: 16 else: 0)

ViewCursor.word_view(p const *word) uint uses mem:
 if words.len==0: return 0
 (if words.ptr==p: words[0] as uint else: 0)+words.len

ViewCursor.saved_size(i uint) uint uses panic:
 defer {assert(pos<=2)}
 if i<text.len: return text.len-i
 0

_mix(a,b,c,d uint) uint:
 x=a+3*b
 y=5*c+7*d
 x+y

_mix_ptr(a,b,c uint,p const *byte) uint uses mem:
 x=a+3*b
 y=5*c+7*(*p as uint)
 x+y

ViewCursor.tail_len(left,right uint) uint:
 while pos!=0: return _mix(30001,30011,30013,(text.len as int) as uint)
 17*left+31*right

ViewCursor.tail_ptr(left,right uint) uint uses mem:
 while pos!=0: return _mix_ptr(40009,40013,40031,data.ptr as const *byte)
 19*left+37*right

main() uses io mem panic:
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
 raw byte[4]=[17,29,31,43]
 words word[4]=[113,211,307,401]
 for k..5:
  n=if k<2: k else: 2
  c=ViewCursor{text="\\t abc"[..k] data=raw[..k] words=words[..k] pos=n}
  p=&c
  print_u(p.byte_view(raw.ptr))
  print_u(c.word_view(words.ptr))
  print_u(c.saved_size(n))
  print_u(p.tail_len(k+11,k+17))
  print_u(c.tail_ptr(k+13,k+19))
  c.pos=0
  q=&c
  q.skip()
  print_u(c.pos)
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
    for k in range(5):
        spaces = min(k, 2)
        yield 16 + k
        yield 113 + k if k else 0
        yield k - spaces
        yield 30001 + 3 * 30011 + 5 * 30013 + 7 * k if spaces else 17 * 11 + 31 * 17
        yield 40009 + 3 * 40013 + 5 * 40031 + 7 * 17 if spaces else 19 * 13 + 37 * 19
        yield spaces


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
        if list(map(int, got.split())) != want:
            raise AssertionError((flags, got))
        trap = subprocess.run([*runner, exe, "bounds"], capture_output=True, timeout=20)
        if trap.returncode != 1 or trap.stdout or b"qq trap 0x05" not in trap.stderr:
            raise AssertionError(trap)
        if flags == ["--release"]:
            release_asm = subprocess.check_output([objdump, "-d", "-M", "intel", exe], text=True, timeout=30)
    asm = subprocess.check_output([objdump, "-d", "-M", "intel", exe], text=True, timeout=30)
    for name in ("window", "span", "address", "ViewCursor.skip"):
        body = asm.split(f"<{name}>:\n", 1)[1].split("\n\n", 1)[0]
        if re.search(r"\bptr\s*\[(?:rbp|rsp)\b", body, re.I):
            raise AssertionError(f"{name} rebuilt the slice in the frame\n{body}")
    body = asm.split("<ViewCursor.saved_size>:\n", 1)[1].split("\n\n", 1)[0]
    if not re.search(r"\bcmp\s+\w+,\s*qword ptr\s*\[\w+\s*\+\s*0x98\]", body, re.I):
        raise AssertionError(body)
    # Profiling changes tail-call selection. Locate the plain release tails by their first arguments.
    insns = release_asm.splitlines()
    for marker in (30001, 40009):
        start = next(i for i, line in enumerate(insns) if re.search(rf",\s*{marker:#x}\s*$", line))
        tail = "\n".join(insns[start:start + 16])
        if not re.search(r"\b(?:leave|pop\s+rbp)\s*\n[^\n]*\bjmp\s", tail, re.I):
            raise AssertionError(tail)
    print(f"PASS x86-64 slice fields, {len(want)} values and a bounds trap per mode")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--objdump", default=_objdump_cmd())
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-x64-slice-") as folder:
        check(args.qq.resolve(), args.objdump, Path(folder))
