#!/usr/bin/env python3
"""Check RV64 conditional bindings, fallback paths and optional argument slots."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from direct_host import direct_runner, verified_artifact
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
TARGET = "riscv64-linux"
SOURCE = """\
mut trace uint = 0
mut drops uint = 0
struct Marker: digit uint
Marker.close() uses state: drops = 10*drops + digit

enum Token: first, second
Token.close() uses state: drops = 10*drops + 7

mark(digit uint, present bool, value i16) ?i16 uses state:
 trace = 10*trace + digit
 if !present: return none
 value

choose(mode uint) i16 uses state:
 if v = mark(1, mode == 0, 0): return v
 elif v = mark(2, mode == 1, -257): return v
 37

owner(digit uint) ?Marker:
 if digit == 0: return none
 Marker{digit}

check_own(take bool) uses state panic:
 pending = owner(3)
 if take:
  if value = pending: drops = 10*drops + value.digit + 5
  else: trap()
 drops = 10*drops + 9

token(present bool) ?Token:
 if present: return Token.first
 none

check_far(index uint, present, take bool) uint uses state:
 data byte[4096]
 data[index] = 53
 pending = token(present)
 if take:
  if value = pending:
   assert(value == Token.first)
   drops = 10*drops + 5
  else: drops = 10*drops + 6
 drops = 10*drops + 9
 data[index] as uint

// Keep the callee separate so that the join is reached from each arm.
apply(f fn(uint,bool) uint,n uint,flag bool) uint: f(n,flag)
frame_size(n uint,mask bool) uint:
 h=if n<126: 2 elif n<=65535: 4 else: 10
 1+h+n+4*(mask as uint)
bits(n uint,flag bool) uint:
 h=match n {0: 7,8: 12,_: 16}
 (h<<1)+(flag as uint)

main() int uses io state panic:
 assert(apply(frame_size,0,false)==3&&apply(frame_size,126,true)==135&&apply(frame_size,65536,false)==65547)
 assert(apply(bits,0,false)==14&&apply(bits,8,false)==24&&apply(bits,9,true)==33)
 assert(choose(0) == 0 && trace == 1)
 trace = 0
 assert(choose(1) == -257 && trace == 12)
 trace = 0
 assert(choose(2) == 37 && trace == 12)
 trace = 0
 while v = mark(3, trace == 0, -7): assert(v == -7)
 assert(trace == 33)
 wide uint = 0xfedcba9876543210
 p ?*uint = &wide
 if ptr = p: assert(*ptr == 0xfedcba9876543210)
 else: trap()
 number ?f32 = -3.25
 if value = number: assert(value == -3.25)
 else: trap()
 if zero = 0 as i16: trap()
 elif signed = -27 as i16: assert(signed == -27)
 else: trap()
 check_own(true)
 assert(drops == 839)
 drops = 0
 check_own(false)
 assert(drops == 93)
 drops = 0
 assert(check_far(4000, true, true) == 53 && drops == 579)
 drops = 0
 assert(check_far(3900, true, false) == 53 && drops == 97)
 drops = 0
 assert(check_far(3800, false, true) == 53 && drops == 69)
 print_u(991)
 0
"""


# Two outgoing pointer slots are reused by the next call. Put the tag in each word in turn.
OPTIONAL_ARGUMENTS = """\
struct Pair: x,y uint
struct Tag: a,b,c byte
struct Wide: pad byte[8],tag Tag

// A narrow return reuses the temporary area before the buffer closes.
collect(p ?const *uint,t ?Tag,stop bool) (bool,bool) uses alloc mem:
 use line=Buf{}
 if v=p: line.push_byte((*v) as byte)
 while tag=t:
  line.push_byte(tag.c)
  break
 if stop: return (false,false)
 (true,line.as_str()=="\\x07\\x05")

record(n,m,k uint,p,q const *uint) uses io: print_u(n+m+k+*p+*q)

small(t ?Tag) Pair:
 v=t ??Tag{0,0,0}
 Pair{v.a as uint,v.b as uint+v.c as uint}

wide(t ?Wide) Pair:
 if v=t: return Pair{v.tag.a as uint,v.tag.b as uint+v.tag.c as uint}
 Pair{0,0}

struct Row: value ?Tag
sum(t Tag,p,q const *byte) uint: t.a as uint+2*(*p as uint)+*q as uint
last(rows Row[2]) uint:
 if rows[0].value==none: return 0
 if v=rows[1].value: return v.c as uint
 0

// The second call fills a recycled argument slot with several narrow stores.
reuse(out *uint):
 a=[Tag{2,3,5},Tag{7,11,13}]
 x=sum(a[0],&a[0].b,&a[1].a)
 y=last([Row{value=a[0]},Row{value=a[1]}])
 p=&a[0].b;q=&a[1].a
 z=sum(a[0],q,p)
 w=last([Row{value=a[0]},Row{value=a[1]}])
 *out=x+y+z+w

main() uses io alloc mem:
 total uint=0
 reuse(&total)
 assert(total==60)
 n=args_len()
 p=Pair{7,9}
 t=Tag{2,3,5}
 a,b=collect(&p.x,none,true)
 c,d=collect(none,t,false)
 e,f=collect(&p.x,t,false)
 assert(!a&&!b&&c&&!d&&e&&f)
 w=Wide{tag=Tag{11,13,17}}
 px=&p.x;py=&p.y
 record(n,n,n,px,if n>0: py else: px)
 p=small(t)
 print_u(p.x+p.y)
 px=&p.x;py=&p.y
 record(n,n,n,px,if n>0: py else: px)
 p=wide(w)
 print_u(p.x+p.y)
"""


SHORT_CIRCUIT = """\
extern getpid() i32

mut route_trace uint = 0

_touch(value bool,digit uint) bool uses state:
 route_trace=10*route_trace+digit
 value

_branches(left,right bool) uint uses state panic:
 route_trace=0
 a=!(left&&!_touch(right,1))||_touch(false,2)
 b=(right||_touch(false,3))&&_touch(left,4)
 c=((_touch(left,5)||true)||getpid()>0)&&(true||getpid()>0)
 if ((_touch(right,6)&&false)&&getpid()>0)||(false&&getpid()>0): trap()
 if !(true||getpid()>0): trap()
 10*route_trace+4*(a as uint)+2*(b as uint)+(c as uint)

main() uses io mem state panic:
 print_u(_branches(false,false))
 print_u(_branches(false,true))
 print_u(_branches(true,false))
 print_u(_branches(true,true))
"""

def run(args, **kwargs):
    result = subprocess.run(args, capture_output=True, text=True, timeout=40, **kwargs)
    if result.returncode:
        raise RuntimeError((args, result.returncode, result.stdout, result.stderr))
    return result


def check_shape(exe):
    tool = shutil.which("riscv64-linux-gnu-objdump") or _objdump_cmd()
    asm = run([tool, "-d", "--no-show-raw-insn", exe]).stdout
    ops = re.findall(r"(?m)^\s*[0-9a-f]+:\s*([^\n]+)$", asm)
    loads = []
    for i, op in enumerate(ops[:-2]):
        if not re.fullmatch(r"lbu\s+t0,\s*(?:0x)?2\(a0\)", op.strip()):
            continue
        if not re.match(r"b(?:eqz|nez|eq|ne)\s+t0,", ops[i + 1].strip()):
            continue
        for payload in ops[i + 2:i + 7]:
            if re.fullmatch(r"lh\s+a0,\s*(?:0x)?0\(a0\)", payload.strip()):
                loads.append(i)
                break
    if len(loads) < 2:
        raise RuntimeError("if and elif must load the tag and signed payload without spilling the address")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        print("SKIP RV64 conditional bindings need Linux RV64 or qemu-riscv64")
        return
    child = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq_rv64_bind_") as path:
        folder = Path(path).resolve()

        def check(name, program, flags, expected):
            source, exe, receipt = (folder / f"{name}{suffix}" for suffix in (".qq", "", ".json"))
            source.write_text(program, encoding="utf-8")
            run([args.qq, "build", *flags, "-t", TARGET, "--verify-output",
                 "--receipt", receipt, "-o", exe, source], env=child)
            verified_artifact(receipt.read_bytes(), exe, TARGET, "--release" in flags)
            behavior = run([*runner, exe])
            if behavior.stdout != expected or behavior.stderr:
                raise RuntimeError((name, behavior.stdout, behavior.stderr))
            return exe

        release = ("--release", "-O3")
        exe = check("bind", SOURCE, release, "991\n")
        print("PASS verified RV64 conditional binding values and cleanup")
        check_shape(exe)
        print("PASS RV64 optional result address kept through if and elif")
        for mode, flags in (("release", release), ("debug", ("--debug",))):
            check(mode, OPTIONAL_ARGUMENTS, flags, "19\n10\n13\n41\n")
        print("PASS RV64 narrow optional arguments reuse outgoing pointer slots")
        for mode, flags in (("development", ()), ("release", ("--release",))):
            check(f"short-circuit-{mode}", SHORT_CIRCUIT, flags, "3565\n4565\n123561\n14567\n")
        print("PASS verified RV64 short-circuit branches omit dead imports and retain evaluation order")


if __name__ == "__main__":
    main()
