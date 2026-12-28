#!/usr/bin/env python3
"""Exercise x86-64 aggregate returns, unpacking and checked assignment."""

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
struct Quad: a,b,c,d uint
struct Padded: marker byte,v uint,code u32
struct Block: data uint[16]

assign_block(dst *Block,src const *Block): *dst=*src

mut source_index uint
left_index() uint uses state:
 source_index=2
 0

assign_index(rows []Block) uses state: rows[left_index()]=rows[source_index]

pack(a,b,c,d uint) Quad: Quad{=a =b =c =d}

reverse(a,b,c,d uint) Quad: Quad{d=a c=b b=c a=d}

patch(x uint) Quad: Quad{c=x}

pad(m byte,v uint,c u32) Padded: Padded{marker=m =v code=c}

result(a,b,c,d uint,ok bool) Quad!badint:
 if !ok: fail badint
 Quad{=a =b =c =d}

unpack(src (uint,uint,uint,uint,?uint)) uint:
 a,b,c,d,e=src
 a*3+b*7+c*9+d*11+(e??31)

replace(src (uint,uint,uint,uint,?uint),v uint) uint:
 a=v
 b=v+1
 a,b,_,d,e=src
 (a^b)+d+(e??41)

quad(q Quad) uint: q.a+3*q.b+5*q.c+7*q.d

main() uses io state:
 dst Block
 src_block Block
 for i..16: src_block.data[i]=11*i+3
 assign_block(&dst,&src_block)
 for x in dst.data: print_u(x)
 rows=[dst,dst,dst]
 rows[1].data[0]=17;rows[2].data[0]=29
 source_index=1
 assign_index(rows[..])
 print_u(rows[0].data[0])
 for i..97:
  a=i*0xa17b3fc9f602b11d
  b=i*5+3
  c=i*11+17
  d=i*19+23
  x=pack(a,b,c,d)
  print_u(quad(x))
  x=reverse(x.a,x.b,x.c,x.d)
  print_u(quad(x))
  print_u(quad(patch(c)))
  p=pad(a as byte,b,c as u32)
  print_u((p.marker as uint)+p.v+(p.code as uint))
  y=result(a,b,c,d,(i&1)==0) !badint {patch(19)}
  print_u(quad(y))
  e ?uint=if i%3==0: none else: b+c
  src=(a,b,c,d,e)
  print_u(unpack(src))
  print_u(replace(src,a))
"""


def expected():
    yield from (11 * i + 3 for i in range(16))
    yield 29
    mask = (1 << 64) - 1
    for i in range(97):
        a = i * 0xa17b3fc9f602b11d & mask
        b, c, d = 5 * i + 3, 11 * i + 17, 19 * i + 23
        packed = (a + 3 * b + 5 * c + 7 * d) & mask
        yield packed
        yield (d + 3 * c + 5 * b + 7 * a) & mask
        yield 5 * c
        yield (a & 255) + b + c
        yield 95 if i & 1 else packed
        yield (3 * a + 7 * b + 9 * c + 11 * d + (b + c if i % 3 else 31)) & mask
        yield ((a ^ b) + d + (b + c if i % 3 else 41)) & mask


def check(qq, objdump, folder):
    source, binary = folder / "aggregate.qq", folder / "aggregate"
    source.write_text(SOURCE)
    runner = direct_runner(TARGET, ROOT)
    assert runner is not None, "requires an x86-64 Linux runner"
    want = list(expected())
    for flags in ([], ["--release"], ["--release", "--profile"]):
        cmd = [qq, "build", "--verify-output", "-t", TARGET, *flags, "-o", binary, source]
        subprocess.run(cmd, check=True, timeout=45)
        got = subprocess.check_output([*runner, binary], timeout=45)
        assert list(map(int, got.split())) == want, flags

    asm = subprocess.check_output([objdump, "-d", "-M", "intel", binary], text=True, timeout=30)
    pack = asm.split("<pack>:\n", 1)[1].split("\n\n", 1)[0]
    unpack = asm.split("<unpack>:\n", 1)[1].split("\n\n", 1)[0]
    # The incoming tuple can still require a copy to its local home.
    moves = r"\b(?:movsd|movups|movdqu)\b"
    assert not re.search(moves, pack), pack
    assert len(re.findall(moves, unpack)) <= 8, unpack
    assign = asm.split("<assign_block>:\n", 1)[1].split("\n\n", 1)[0]
    assert len(re.findall(r"\bcallq?\b", assign)) == 1, assign
    print(f"PASS x86-64 aggregate returns, unpacking and assignment, {len(want)} values in each mode")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--objdump", default=_objdump_cmd())
    args = parser.parse_args()
    if not __debug__:
        parser.error("verification checks require Python assertions")
    with tempfile.TemporaryDirectory(prefix="qq-aggregate-") as tmp:
        check(args.qq.resolve(), args.objdump, Path(tmp))
