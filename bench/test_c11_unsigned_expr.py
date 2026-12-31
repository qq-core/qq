#!/usr/bin/env python3
"""Compile long unsigned expressions with stock C11 limits and check grouping and evaluation order."""
import argparse
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def check(qq, cc, work):
    src, c, exe = work / "chain.qq", work / "chain.c", work / "chain"
    # Mixing + and - prevents a same-operator shortcut from hiding excess nesting.
    chain = "+\n ".join(["+".join(["x+x-y"] * 8)] * 8)
    src.write_text(f"""
fold(x,y uint) uint: (
 {chain})
group(x,y,z u32) u32: ((x-(y-z))*(y+z))^((x|y)&z)
step(p *uint) uint {{ *p+=1; *p }}
struct Marker:
Marker.address() uint: self as uint
struct Header: start Marker
struct Record: bytes0 byte[0],start Marker,h Header,n uint,end Marker,items Header[2],tags Marker[2]
same(a,b const *Marker) bool: a==b
view(p const *Marker,a const []Marker) bool uses mem: same(p,a.ptr)&&same(p,&a[0])
check_bytes(r const *Record) bool uses mem:
 s=r.bytes0[0..0]
 s.ptr==r.bytes0.ptr
Record.check(t *uint) bool uses mem:
 if !same(&start,&self.h.start)||same(&self.start,&self.end): return false
 if end.address()!=(&end as uint)||tags[1].address()!=end.address(): return false
 if !view(tags.ptr,tags[1..])||!view(&end,tags): return false
 same(&end,&items[step(t)-1].start)&&same(&self.end,&(self.tags as Marker[2])[step(t)-1])
struct Cell: x uint
struct Row: cells Cell[2]
Cell.plus(n uint) uint: x+n
Cell.add(n uint): x+=n
Row.read(t *uint) uint:
 match self:
  _: self.cells[step(t)-1].plus(step(t))
Row.update(t *uint): self.cells[step(t)-2].add(step(t))
main() uses io mem:
 r Record
 checks=0
 assert(check_bytes(&r)&&r.check(&checks)&&checks==2)
 n=args_len()
 print_u(fold(n,n+1))
 print_u(group(n as u32,7,3) as uint)
 print_u(n+step(&n)-step(&n)+(step(&n)-step(&n)))
 print_u(n)
 row=Row{{[Cell{{n}},Cell{{0}}]}}
 t=0
 print_u(row.read(&t))
 row.update(&t)
 print_u(row.cells[1].x)
 print_u(t)
""")
    subprocess.run([qq, "build", "--release", "-t", "c11", "-o", c, src], check=True, timeout=60)
    flags = ["-std=c11", "-O3", "-Wparentheses", "-Wcast-qual", "-Werror"]
    subprocess.run([cc, *flags, c, "-o", exe], check=True, timeout=30)
    for n in (1, 3, 6):
        got = subprocess.check_output([exe] + ["x"] * (n - 1), timeout=10)
        group = ((n - (7 - 3)) * (7 + 3)) ^ ((n | 7) & 3)
        expected = [64 * (n - 1), group % (1 << 32), (n - 2) % (1 << 64), n + 4, n + 6, 4, 4]
        if list(map(int, got.split())) != expected:
            raise SystemExit(f"Wrong expression result for n={n}, expected {expected}, got {got!r}")
    print("PASS long C11 chain, grouped arithmetic, bitwise operations and ordered calls")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--cc", default="clang")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        check(args.qq.resolve(), args.cc, Path(tmp))
