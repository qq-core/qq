#!/usr/bin/env python3
"""Run strict MIR C11 bodies and compare their results with the ordinary C11 path."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile

from test_shared_mir import ROOT


SOURCES = {
    "path_queries": ("""struct Path: text str
mut digits uint=0

mark(n uint) uint uses state:
 digits=digits*10+n
 n

directory(x Path) bool uses io panic state:
 name=x.text[1..2]
 if !file_exists(name)||sys_path_kind(name)!=2||mkdir(name)==0: return false
 rc=sys_rename(x.text[mark(1)..mark(2)],x.text[mark(if digits==12: 3 else: 0)..mark(3)])
 rc<0&&digits==1233

main() int uses io panic state: if directory(Path{text="x.y"}): 42 else: 1
""", 42, 3),
    "descriptor_query": ("""mut digits uint=0

mark(n,value uint) uint uses state:
 digits=digits*10+n
 value

probe(s str) int uses io panic state:
 abi=sys_fs_at(-(mark(1,1) as i8),mark(2,256) as u16,s[..mark(3,0)],s[mark(4,s.len)..])
 if digits!=1234||abi<0||abi!=sys_fs_at(-1,256,"",""): return 1
 if sys_fs_at(-1,256,s,"")!=-2||sys_fs_at(-1,256,"",s)!=-2: return 2
 if sys_fs_at(-1,256|(1<<40),"","")!=-2: return 3
 42

main() int uses io panic state: probe("abc")
""", 42, 3),
    "time_calls": ("""measure(boot bool,delay u16) int uses io sync:
 start=clock_ns()
 sleep_ns(delay)
 wall=sys_clock_ms(boot)
 if clock_ns()<start: return 1
 if wall==(0x8000_0000_0000_0000 as int): return 2
 42

main() int uses io sync: measure(args_len()>1,1)
""", 42, 2),
    "runtime_queries": ("""measure() int uses io:
 start=clock_ns()
 cores=cpu_count()
 pid=sys_getpid()
 wall=sys_unix_ms()
 if cores==0||pid==0: return 1
 if clock_ns()<start: return 2
 if wall< -1: return 3
 42

main() int uses io: measure()
""", 42, 2),
    "dns_getters": ("""import std/dns

main() int:
 h=dns.Header{flags=0xa803}
 (10*h.opcode()+h.rcode()) as int
""", 53, 3),
    "method_inputs": ("""mut offset int=5
struct Mark: n int
Mark.close(): assert(n>0)
struct Pair: n,more int
Pair.bump(by int): n+=by
Pair.read(k int) int uses state: offset+2*n+k
make(x int) (int,int): (x,x+1)
main() int uses state:
 use mark=Mark{2}
 a,b=make(mark.n)
 p=Pair{n=7}
 p.bump(a)
 p.read(b)
""", 26, 5),
    "arguments": ("""twice(n i8) int:
 x i16=n
 2*x+1

expect(value bool):
 assert(value)

pick(a,b bool,c int) int:
 if a && !b: return c
 91

main() int:
 assert(twice(-128)== -255)
 d int = 4
 d -= 4
 result = pick(c=twice(19),b=false && 1/d==0,a=true || 2%d==0)
 expect(result==39)
 result
""", 39, 4),
    # Clang can inline both calls. The second Boolean must store zero even when x is 24.
    "callback_bool": ("""score(flag bool) uint: (if flag: 100 else: 0)+(flag as uint)

main() int:
 f=score
 x=f(true)-77
 f((x^42)<15||x%2!=0) as int
""", 0, 2),
    "nested_match": ("""read(k int) int!empty:
 if k==0: return 5
 fail empty

pick(k int) int:
 n int=read(k) catch {
  empty {
   match k { 1 => 8, 2 => return 31 }
  }
 }
 n+10

main() int: pick(0)+pick(1)+pick(2)+pick(3)
""", 74, 3),
    "compound_update": ("""struct Cell: value int

change(which int,delta i8) int:
 n int=3
 c=Cell{5}
 row int[2]=[7,9]
 i uint=0
 n+=match which {
  1 {
   n=11
   13 }
  _: 17 }
 c.value-=match which {
  1 {
   c.value=29
   n }
  _: delta }
 row[i]*=match which {
  1 {
   i=1
   c.value }
  _: 2 }
 n+2*c.value+row[0]+row[1]+(i as int)

main() int: change(1,2)+change(0,-2)
""", 136, 2),
    "trap_order": ("""stop(n int) int uses panic:
 if n == 0: trap()
 n

divide(n int) int: 17 / n

choose(left,right int) int: left + right

main() int uses panic: choose(right=stop(0),left=divide(0))
""", 1, 4),
    "text_index": (r"""const KEY="\0\xff*"
pick(n i8) int:
 total int=0
 for i,x in KEY if x!=0:
  if i==1&&x!=255: return 1
  if i==2: total+=x as int
 if "\0\xff*"[n]!=255: return 2
 total

main() int: pick(1)
""", 42, 2),
    "shared_borrows": ("""read(a const *i16,add int,b const *bool,c,d const *byte) int:
 if !*b: return 1
 (*a as int)+add+(*c as int)+(*d as int)

relay(b const *bool,a i16,x byte) int:
 y=x
 y+=1
 read(c=&y,add=15,b=b,d=&y,a=&a)

main() int:
 yes=true
 relay(&yes,-173,99)
""", 42, 3),
    "narrow": ("""check(a,b i16,k int) int:
 assert(a * b == 48)
 assert(a / -1 == 32765)
 assert(a >> k == -1)
 assert(a << k == 0)
 bits = a as u16
 assert(bits == 32771)
 assert((bits as i16) == a)
 assert((a as bool) && !(0 as bool))
 17

main() int: check(-32765,16,-1)
""", 17, 2),
    "record_locals": ("""struct Pair: a,b i16, keep bool
struct Nested: pair,other Pair, ready bool
struct Counter: n uint

adjust(a int,ready bool) int:
 original=Nested{ready=ready pair=Pair{b=7 keep=ready&&a>0 a=a as i16} other=Pair{b=13}}
 saved=original
 original.pair.a+=3
 assert(saved.pair.keep==ready&&original.other.a==0&&original.other.b==13&&!saved.other.keep)
 if !(original.ready && saved.pair.b==7): return -1
 (original.pair.a as int)+(saved.pair.a as int)

read(n uint) int:
 counter=Counter{n}
 counter.n as int

main() int: adjust(17,true)+read(2)+adjust(5,false)
""", 38, 3),
    "common_binary": ("""_small(x i16) i16!missing:
 if x==0: fail missing
 x

_mix(lo i16,hi u16,signed i32,f f32,g f64) int!missing:
 if hi<=signed||signed>=lo: return 1
 if hi/signed != -8191||hi%signed != 7: return 2
 if (signed-_small(lo)?) != -3: return 3
 if lo+signed != -13: return 4
 if (hi|70000 as u32)!=131071: return 5
 if f+g<=f||g+f!=16777217.0: return 6
 if !((lo<signed)<(hi>signed)): return 7
 count=64 as uint
 if (lo>>count)!=lo: return 8
 (signed+hi-65486) as int

main() int!missing: _mix(-5,65535,-8,16777216.0,1.0)?
""", 41, 3),
    "record_defaults": ("""struct Pair: left,right int
struct Box: pair Pair,ready bool

choose(branch bool,n i8) int:
 box Box
 if branch:
  box.pair.left=n
  box.ready=true
 else: box.pair.right-=n
 assert(box.ready==branch)
 box.pair.left<<=1 as uint
 box.pair.left+box.pair.right

main() int: choose(true,9)+choose(false,-5)
""", 23, 2),
    "text_match": (r"""const HIGH="12345678\xff"
score(s str) int:
 match s:
  "": 3
  "a","b": 7
  "12345678\0": 9
  HIGH: 11
  _: 13

main() int: score("")+score("b")+score("12345678\0")+score(HIGH)+score("12345678")
""", 43, 2),
    "record_order": ("""struct Pair: left,right int

stop(n int) int uses panic:
 if n == 0: trap()
 n

divide(n int) int: 17 / n

main() int uses panic:
 box=Pair{right=stop(0) left=divide(0)}
 box.left
""", 1, 3),
}
REJECT = "qq build: the MIR C11 path cannot compile this program yet"


def propagation_source(gate, first, second):
    return f"""step(a,b int) int!missing|negative:
 if b==0: fail missing
 if b<0: fail negative
 84/b+a

validate(n int) void!missing:
 if n==0: fail missing

forward(n int) void!missing: return validate(n)?

pick(p int,q f64) int:
 if p!=54: return 0
 p-(q as int)

work(n,later int) int!missing|negative:
 value=pick(q=(11+step(5 as u8,n)?) as f32,p=(21+step(b=later,a=(-9) as i8)?) as u32)
 value+=step(4,3)?
 value

main() int!missing|negative:
 forward({gate})?
 work({first},{second})?
"""


def record_propagation_source(value):
    return f"""struct Box: value int
struct Input: parcel Box

read(n int) int!missing:
 request=Input{{Box{{5}}}}
 if n==0: fail missing
 request.parcel.value*n

use_box(n int) int!missing:
 box=Box{{19}}
 box.value+=read(n)?
 box.value

main() int!missing: use_box({value})?
"""


def call(*args):
    return subprocess.run(args, cwd=ROOT, capture_output=True, check=False, timeout=90)


def require_ok(*args):
    result = call(*args)
    if result.returncode:
        raise ValueError(f"{args} exited {result.returncode}\n{result.stderr.decode(errors='replace')}")
    return result


def check_program(qq, compiler, work, name, source, exit_code, bodies, flags, error_tag=None, stdout=b"", stderr=b""):
    fixture = work / f"{name}.qq"
    fixture.write_text(source, encoding="utf-8")
    outcomes = []
    for mode in ("ordinary", "mir"):
        c_src = work / f"{name}.{mode}.c"
        binary = c_src.with_suffix("")
        opt = ("--mir", "--timings") if mode == "mir" else ()
        build = require_ok(qq, "build", *flags, *opt, "-t", "c11", "-o", c_src, fixture)
        generated = c_src.read_text(encoding="utf-8")
        count = generated.count("/* MirV2 */")
        if mode == "mir":
            actual = re.findall(rb"^mir: (\d+) functions$", build.stderr, re.M)
            definitions = re.findall(r"^.* qqf_\d+\(.*\) \{$", generated, re.M)
            if count != bodies or actual != [str(bodies).encode()] or len(definitions) != bodies:
                raise ValueError(f"{name} expected {bodies} verified bodies, got {count} markers and {actual}")
        elif count != 0:
            raise ValueError(f"{name} ordinary C11 unexpectedly used MIR")
        require_ok(compiler, "-std=c11", "-O2", "-pedantic-errors", "-fsanitize=undefined",
                   "-fno-sanitize-recover=all", c_src, "-lm", "-pthread", "-o", binary)
        run = call(binary)
        outcomes.append((run.returncode, run.stdout, run.stderr))
    ordinary, mir = outcomes
    if mir != ordinary or mir[0] != exit_code or mir[1] != stdout:
        raise ValueError(f"{name} expected status {exit_code} and output {stdout!r}, ordinary={ordinary!r}, MIR={mir!r}")
    if name in ("trap_order", "record_order"):
        if not re.match(rb"qq trap 0x0*4\b", mir[2]):
            raise ValueError(f"{name} changed evaluation order: {mir[2]!r}")
    else:
        expected = f"qq error: {error_tag}\n".encode() if error_tag is not None else stderr
        if mir[2] != expected:
            raise ValueError(f"{name} expected stderr {expected!r}, got {mir[2]!r}")


def check_reject(qq, work, flags):
    sources = (
        "mut state_values uint[2] = [2, 4]\nmain() int uses state: state_values[1] as int\n",
        "step(n int) int: n * 2 + 1\npacked struct Box: value int\n"
        "pick(n int) int:\n box=Box{n}\n box.value\nmain() int: step(20)+pick(1)\n",
        "detail(n int) int!missing(int): fail missing(n)\nmain() int!missing(int): detail(3)?\n",
        "step(n int) int!missing:\n defer: assert(n==0)\n fail missing\n"
        "main() int!missing: step(0)?\n",
    )
    fixture = work / "unsupported.qq"
    result = work / "unsupported.c"
    receipt = work / "unsupported.json"
    marker, evidence = b"existing output\n", b"existing receipt\n"
    for source in sources:
        fixture.write_text(source, encoding="utf-8")
        require_ok(qq, "build", *flags, "-t", "c11", "-o", work / "ordinary.c", fixture)
        result.write_bytes(marker)
        receipt.write_bytes(evidence)
        rejected = call(qq, "build", *flags, "--mir", "--timings", "-t", "c11", "--receipt", receipt,
                        "-o", result, fixture)
        unchanged = result.read_bytes() == marker and receipt.read_bytes() == evidence
        selected = re.findall(rb"^mir: (\d+) functions$", rejected.stderr, re.M)
        if rejected.returncode != 1 or REJECT.encode() not in rejected.stderr or selected != [b"0"] or not unchanged:
            raise ValueError(f"strict C11 did not preserve existing output and receipt: {rejected.stderr!r}")


def check_test_groups(qq, work, flags):
    fixture = work / "selected_test.qq"
    fixture.write_text("""add(x uint) uint: x+1
main() int: 17
test "number first": assert(add(41)==42)
test "number second": assert(add(4)==9)
packed struct Box: value int
pick(n int) int:
 box=Box{n}
 box.value
test "packed value": assert(pick(7)==7)
""", encoding="utf-8")
    command = (qq, "test", *flags, "-t", "native", "--json", "--timings", fixture)
    cases = [("number first", True), ("number second", False), ("packed value", True)]
    for options, expected, counts in (
        ((), cases, []),
        (("--mir", "-k", "first"), cases[:1], [b"2"]),
        (("--mir", "-k", "number"), cases[:2], [b"3"]),
        (("--mir",), [(name, False) for name, _ in cases], [b"0"]),
    ):
        result = call(*command, *options)
        data = json.loads(result.stdout)
        actual = [(item["name"], item["ok"]) for item in data["cases"]]
        failed = sum(not ok for _, ok in expected)
        selected = re.findall(rb"^mir: (\d+) functions$", result.stderr, re.M)
        if (result.returncode != int(failed > 0) or data["failed"] != failed or actual != expected
                or selected != counts or (b"cannot compile this test group" in result.stderr) != (counts == [b"0"])):
            raise ValueError(f"native test selection {options} gave {result!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--cc", default="clang")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_mirv2_c11_") as folder:
        work = Path(folder)
        for flags in ((), ("--release",)):
            for name, (source, status, bodies) in SOURCES.items():
                check_program(args.qq.resolve(), args.cc, work, name, source, status, bodies, flags)
            numeric = r"""step(value i16,s str) uint uses io panic:
 print_i(value)
 puts(s[1..])
 args_len()

main() int uses io panic:
 print_u(step(-7,"xa\x00b")+step(-3,"x"))
 eputs("err\x00")
 print_f(0.25)
 0
"""
            check_program(args.qq.resolve(), args.cc, work, "numeric", numeric, 0, 2, flags,
                          stdout=b"-7\na\x00b\n-3\n\n2\n0.25\n", stderr=b"err\x00\n")
            cases = (
                ("success", 1, 4, 2, 49, None),
                ("void", 0, -1, 2, 1, "missing"),
                ("first", 1, 0, -1, 1, "missing"),
                ("second", 1, 4, -1, 1, "negative"),
            )
            for name, gate, first, second, status, tag in cases:
                check_program(args.qq.resolve(), args.cc, work, f"propagate_{name}",
                              propagation_source(gate, first, second), status, 6, flags, error_tag=tag)
            for value, status, tag in ((2, 29, None), (0, 1, "missing")):
                check_program(args.qq.resolve(), args.cc, work, f"record_propagate_{value}",
                              record_propagation_source(value), status, 3, flags, error_tag=tag)
            check_reject(args.qq.resolve(), work, flags)
            check_test_groups(args.qq.resolve(), work, flags)
    print("Strict MIR C11 agrees with ordinary C11 and preserves output on rejection")


if __name__ == "__main__":
    main()
