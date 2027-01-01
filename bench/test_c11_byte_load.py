#!/usr/bin/env python3
"""Check unaligned C11 loads, result width, byte order and a checked short read."""
import argparse
from pathlib import Path
import subprocess
import tempfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
LE = '(p[i] as uint)|((p[i+1] as uint)<<8)|((p[i+2] as uint)<<16)|((p[i+3] as uint)<<24)|((p[i+4] as uint)<<32)|((p[i+5] as uint)<<40)|((p[i+6] as uint)<<48)|((p[i+7] as uint)<<56)'
PROGRAM = """
struct View: p const *byte
View.be(o uint) uint uses mem:
 ((p[o] as uint)<<24)|((p[o+1] as uint)<<16)|((p[o+2] as uint)<<8)|(p[o+3] as uint)
le(p const *byte,i uint) uint uses mem:
 @LE@
crc(p const *byte,i uint) word uses mem:
 crc32_u64(0,@LE@)
small(s str,i uint) uint:
 (s[i] as uint)|((s[i+1] as uint)<<8)|((s[i+2] as uint)<<16)|((s[i+3] as uint)<<24)
wide(p str,i uint) uint:
 @LE@
offset(p const []byte,i uint) uint:
 (p[i+4] as uint)|((p[i+3] as uint)<<8)|((p[i+2] as uint)<<16)|((p[i+1] as uint)<<24)
main() uses io:
 src="0123456789"
 n=args_len()
 if n==6:
  p=arg(1)
  a byte[1]
  i=0
  trust { memzero(a.ptr+((@LE@)&0),0) }
  return
 if n==5 { print_u(small(src[..n-2],0)); return }
 if n==4 { print_u(wide(src,n-5)); return }
 if n==3 { print_u(wide(src,n)); return }
 if n==2 { print_u(small(src,n+5)); return }
 trust:
  r=View{p=src.ptr}
  print_u(r.be(n)<<32)
  print_u(crc(src.ptr,n))
  print_u(le(src.ptr,n))
 print_u(small(src,n))
 print_u(wide(src,n+1))
 print_u(offset(src as const []byte,n-2))
""".replace("@LE@", LE)


PACKED = """
import std/mem

packed struct Slot: tag byte,x uint,mark byte,y uint

exchange(x,y *uint) uint:
 mem.swap(x,y)
 mem.replace(x,345)

struct Batch: xs f64[4]
packed struct Packet: tag byte,batch Batch,tail byte

next(n *uint) uint:
 i=*n
 (*n)++
 i

product(a,b const *f64,c *f64,n,m uint) uses mem:
 for k..n:
  x=a[k]
  row=k*m
  for j..m: c[j]+=x*b[row+j]

first(p const *Batch) f64: p.xs[0]
Batch.last() f64: xs[3]
Batch.read(n *uint) f64: self.xs[next(n)]
Batch.write(n *uint): self.xs[next(n)]=self.xs[next(n)]
last(p *Batch) f64: p.last()
copy(p const *Batch) Batch: *p

update(p *f64,n *uint) uses mem:
 p[next(n)]+=2.0

check(v const []f64,i uint) f64: v[i]

read_view(p const *Batch,n *uint) f64:
 start=next(n)
 row=p.xs[start..next(n)+2]
 check(p.xs,1)+check(row[1..],0)+(row?[2]??0.0)


indexed(p *Batch,n *uint) uses mem:
 update(p.xs.ptr,n)
 v=p.xs[..]
 v[next(n)]+=3.0
 assert(check(v,0)==8.0&&check(v,1)==5.0)
 assert((v?[2]??0.0)==3.0&&(v?[4]??7.0)==7.0)
 sum=0.0
 for i,x in v if i!=1: sum+=x
 assert(sum==15.0)

at(p const *Batch,i uint) f64:
 with p
 xs[i]

adjust(p *Batch,n *uint) uses mem:
 with p
 inputs=[3.0,5.0]
 add=inputs[..]
 xs[next(n)]+=add[next(n)]

suffix(p const *Batch,start uint) f64:
 with p
 sum=0.0
 i=start
 for x in xs[next(&i)..]: sum+=x
 assert(i==start+1)
 sum

packed struct Values: tag byte,items Vec<uint>

total(v const []uint) uint:
 sum=0
 for x in v: sum+=x
 sum

verify(v *Vec<uint>) uses mem:
 assert(v?[0]==4&&v?[3]==none)
 v[0]+=1
 assert(v[0]==5&&total(v[1..])==9)
 sum=0
 for x in v: sum+=x
 assert(sum==14&&total(v)==sum)

main() uses mem alloc:
 slot=Slot{31,123,42,234}
 assert(exchange(&slot.x,&slot.y)==234)
 assert(slot.x==345&&slot.y==123&&slot.tag==31&&slot.mark==42)
 values=[Values{1,[4,8,1]},Values{2,[4,8,1]}]
 for i..2: verify(&values[i].items)
 packets Packet[2]
 weights=[1.0,2.0,1.0,2.0,1.0,2.0,1.0,2.0]
 for i..2:
  packets[i]=Packet{tag=37 batch=Batch{xs=[1.0,2.0,3.0,4.0]} tail=41}
  n=0
  assert(at(&packets[i].batch,1)==2.0)
  assert(read_view(&packets[i].batch,&n)==7.0&&n==2)
  n=0
  adjust(&packets[i].batch,&n)
  assert(suffix(&packets[i].batch,1)==9.0)
  value=copy(&packets[i].batch)
  out f64[2]
  product(packets[i].batch.xs.ptr,weights.ptr,out.ptr,4,2)
  assert(out[0]==15.0&&out[1]==30.0)
  assert(n==2&&first(&packets[i].batch)==6.0&&value.xs[1]==2.0)
  n=0
  indexed(&packets[i].batch,&n)
  assert(n==2&&last(&packets[i].batch)==4.0&&packets[i].tag==37&&packets[i].tail==41)
  p=&packets[i].batch
  n=0
  assert(p.read(&n)==8.0&&n==1)
  p.write(&n)
  assert(n==3&&p.xs[1]==3.0&&p.xs[2]==3.0)
"""


def packed_bindings(qq, cc, tmp):
    src, c, exe = tmp / "packed.qq", tmp / "packed.c", tmp / "packed"
    src.write_text(PACKED)
    for flags in ([], ["--release"]):
        subprocess.run([qq, "build", *flags, "-t", "c11", "-o", c, src], check=True, timeout=60)
        subprocess.run([cc, "-std=c11", "-O2", "-fsanitize=alignment", "-fno-sanitize-recover=alignment",
                        "-Werror", "-Wcast-qual", "-Wno-address-of-packed-member", c, "-o", exe],
                       check=True, timeout=30)
        subprocess.run([exe], check=True, timeout=10)
    print("PASS packed pointer projections, field updates and index order")


def check(qq, cc, tmp):
    src, c, exe = tmp / "read.qq", tmp / "read.c", tmp / "read"
    src.write_text(PROGRAM)
    subprocess.run([qq, "build", "--release", "-t", "c11", "-o", c, src], check=True, timeout=60)
    code = c.read_text()
    if not all(name in code for name in ("qq_le32(&", "qq_le64(&", "qq_crc_le64(&", "qq_idx(")):
        raise SystemExit("Expected separate unaligned word, CRC and checked loads")
    if code.count(".ptr[qq_idx(") != 4:
        raise SystemExit("Expected one range check for each of the four checked word loads")
    expect = [int.from_bytes(b"1234", "big") << 32, zlib.crc32(b"12345678", 0xffffffff) ^ 0xffffffff,
              int.from_bytes(b"12345678", "little"),
              int.from_bytes(b"1234", "little"), int.from_bytes(b"23456789", "little"),
              int.from_bytes(b"0123", "big")]
    subprocess.run([cc, "-std=c11", "-O3", c, "-o", exe], check=True, timeout=30)
    if list(map(int, subprocess.check_output([exe], timeout=10).split())) != expect:
        raise SystemExit("Wrong byte order or result width")
    for n, case in enumerate(("short word", "short double word", "wrapped end", "short slice", "unused argument"), 1):
        result = subprocess.run([exe] + ["x"] * n, capture_output=True, timeout=10)
        if result.returncode != 1 or not result.stderr.startswith(b"qq trap 0x05 (bounds) at read.qq:"):
            raise SystemExit(f"Missing bounds trap for {case} {result!r}")
    print("PASS unaligned loads, both byte orders, wrapped start and checked short reads")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--cc", default="clang")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        check(args.qq.resolve(), args.cc, Path(work))
        packed_bindings(args.qq.resolve(), args.cc, Path(work))
