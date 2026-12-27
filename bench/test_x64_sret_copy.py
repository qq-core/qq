#!/usr/bin/env python3
"""Check that verified x86-64 aggregate returns copy directly to the result."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from direct_host import direct_runner
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-linux"


def program(words):
    fields = ", ".join(f"x+{i}" for i in range(words))
    return f"""\
struct Row: words uint[{words}]

pick(rows const []Row, i uint) Row: rows[i]

pick_status(rows const []Row, i uint, ok bool) Row!badint:
 if !ok: fail badint
 return rows[i]

cleanup(rows []Row, i uint) Row:
 defer:
  rows[i].words[0] += 100
 return rows[i]

check(rows const []Row, i, want uint) Row ens ret.words[0] == want: rows[i]
row(x uint) Row: Row{{words=[{fields}]}}
key(r Row) uint: r.words[0]+17*r.words[{words-1}]

main() uses io:
 rows = [row(11), row(19), row(29)]
 if args_len() == 2:
  print_u(key(pick(rows[..], 3)))
  return
 if args_len() == 3:
  print_u(key(check(rows[..], 1, 0)))
  return
 print_u(key(pick(rows[..], 1)))
 print_u(key(cleanup(rows[..], 0)))
 print_u(rows[0].words[0])
 rows[0] = pick(rows[..], 2)
 print_u(key(rows[0]))
 print_u(key(check(rows[..], 1, 19)))
 hit=pick_status(rows[..], 1, true) !badint {{ row(7) }}
 miss=pick_status(rows[..], 1, false) !badint {{ row(7) }}
 print_u(key(hit))
 print_u(key(miss))
"""


def check_shape(objdump, exe, words):
    syntax = "--x86-asm-syntax=intel" if "llvm" in Path(objdump).name else "-Mintel"
    dis = subprocess.check_output([objdump, "-d", syntax, "--no-show-raw-insn", exe], text=True)
    # The stripped release image emits the declared getter first.
    body = re.search(r"^[0-9a-f]+ <\.text>:\n(.*?^\s*[0-9a-f]+:\s+retq?\b[^\n]*)",
                     dis, re.MULTILINE | re.DOTALL)
    assert body, dis[:1500]
    if words is None:
        # A simple option needs no scratch slot for its payload or tag.
        assert not re.search(r"\[(?:rbp|rsp)\b", body[1], re.IGNORECASE), body[1]
    elif words == 4:
        moves = re.findall(r"^\s*[0-9a-f]+:\s+mov(?:sd|ups|dqu)\s+[^\n]*\[", body[1], re.MULTILINE)
        assert 1 <= len(moves) <= 8, body[1]
    else:
        calls = re.findall(r"^\s*[0-9a-f]+:\s+callq?\b", body[1], re.MULTILINE)
        assert len(calls) <= 1, body[1]


def build(compiler, source, text, *flags):
    source.write_text(text, encoding="utf-8")
    exe = source.with_suffix("")
    receipt = source.with_suffix(".json")
    child_env = dict(os.environ)
    child_env.setdefault("QQ_STD", str(ROOT / "std"))
    subprocess.run([compiler, "build", "--release", *flags, "-t", TARGET, "--verify-output",
                    "--receipt", receipt, "-o", exe, source], check=True, env=child_env, timeout=30)
    data = json.loads(receipt.read_text())
    assert data["backend_verified"] and data["artifact_sha256"] == hashlib.sha256(exe.read_bytes()).hexdigest(), data

    return exe


def check_case(compiler, objdump, runner, directory, words):
    exe = build(compiler, directory / f"row{words}.qq", program(words), "--strip-traps")

    def key(x):
        return x + 17 * (x + words - 1)
    expected = "".join(f"{n}\n" for n in (key(19), key(11), 111, key(29), key(19), key(19), key(7))).encode()
    assert subprocess.check_output([*runner, exe], timeout=10) == expected
    for args, trap in ((["bounds"], b"05"), (["bad", "contract"], b"03")):
        run = subprocess.run([*runner, exe, *args], capture_output=True, timeout=10)
        assert (run.returncode, run.stdout, run.stderr) == (1, b"", b"qq trap 0x" + trap + b"\n"), run
    check_shape(objdump, exe, words)


def check_narrow_option(compiler, objdump, runner, directory):
    # Bit 32 marks a present word even when the increment wraps to zero.
    exe = build(compiler, directory / "narrow.qq", """\
advance(x word) ?word:
 x++
 x

pick(x byte,i uint) ?byte!badint:
 if i==1: return none
 if i==2: fail badint
 x

read(x half,p *half) ?half:
 defer: *p+=1
 x

main() uses io:
 inc fn(word) ?word=advance
 assert((inc(0x7fff_ffff)??1)==0x8000_0000)
 assert((inc(0xffff_ffff)??1)==0)
 good=pick(255,0) !badint {0}
 miss=pick(255,1) !badint {0}
 bad=pick(255,2) !badint {7}
 assert((good??0)==255&&miss==none&&(bad??0)==7)
 p half=65535
 assert((read(p,&p)??0)==65535&&p==0)
 print_u(good??0)
""")
    assert subprocess.check_output([*runner, exe], timeout=10) == b"255\n"
    check_shape(objdump, exe, None)


def check_optional(compiler, runner, directory, *flags):
    # The hidden result register shifts the last arguments onto the stack.
    # A present zero, a missing payload and an early trap must stay distinct.
    exe = build(compiler, directory / "option.qq", """\
struct Field: offset uint,enabled bool
pick(s str,a,b,c,d uint,f Field,p *uint) ?half:
 i=*p
 if !f.enabled||i>=s.len: return none
 value=(((s[i] as uint)+a+(b^c)-f.offset)/d) as half
 *p=i+1
 value
main() uses io:
 read fn(str,uint,uint,uint,uint,Field,*uint) ?half=pick
 p=0
 h=Field{69,true}
 if args_len()>1 {print_u(read("a",0,0,0,0,h,&p)??1);return}
 x=read("AB",1,2,1,1,h,&p) else {assert(false);return}
 assert(x==0&&p==1)
 assert(read("AB",1,2,1,0,Field{1,false},&p)==none&&p==1)
 assert((read("AB",1,2,1,1,h,&p)??0)==1&&p==2)
 assert(read("AB",1,2,1,0,h,&p)==none&&p==2)
 print_u(p)
""", "--mir", *flags)
    assert subprocess.check_output([*runner, exe], timeout=10) == b"2\n"
    failure = subprocess.run([*runner, exe, "zero"], capture_output=True, timeout=10)
    message = b"qq trap 0x10\n" if flags else b"qq trap 0x10 (div0) at option.qq:5\n"
    assert (failure.returncode, failure.stdout, failure.stderr) == (1, b"", message), failure


def check_forward(compiler, objdump, runner, directory):
    exe = build(compiler, directory / "forward.qq", """\
struct Out: x,a,b uint
struct Box: x uint
Box.swap(a,b uint) Out:
 a+=1
 self.pack(b,a)
Box.pack(a,b uint) Out: Out{x,a,b}

checked(x uint) Out!badint:
 if x==0: fail badint
 Out{x,1,2}
forward(x uint) Out!badint: checked(x)?
clean(p *Box) Out:
 defer: p.x+=100
 return p.swap(33,44)

main() uses io:
 b=Box{7}
 r=b.swap(11,22)
 assert(r.x==7&&r.a==22&&r.b==12)
 c=clean(&b)
 assert(c.x==7&&c.a==44&&c.b==34&&b.x==107)
 good=forward(b.x) !badint { Out{} }
 bad=forward(0) !badint { Out{9,8,7} }
 assert(good.x==107&&good.a==1&&good.b==2)
 assert(bad.x==9&&bad.a==8&&bad.b==7)
 print_u(b.x)
""")
    assert subprocess.check_output([*runner, exe], timeout=10) == b"107\n"
    listing = subprocess.check_output([objdump, "-d", "--no-show-raw-insn", exe], text=True)
    # The release image emits swap and pack first. Profiling disables sibling jumps.
    code = re.findall(r"^\s*([0-9a-f]+):\s+(\w+)[ \t]*([^\n]*)$", listing, re.M)
    end = next(i for i, (_, op, _) in enumerate(code) if op in ("jmp", "jmpq", "ret", "retq"))
    _, op, dest = code[end]
    assert op.startswith("jmp") and dest.startswith("0x"), f"expected a sibling jump from swap{listing[:950]}"
    assert not any(op.startswith("call") for _, op, _ in code[:end]), code[:end]
    _, last, arg = code[end - 1]
    assert last.startswith("leave") or (last.startswith("pop") and arg == "%rbp"), code[:end]
    assert int(dest.split()[0], 16) == int(code[end + 1][0], 16), code[:end + 2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--objdump", default=_objdump_cmd())
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        raise SystemExit("A native x86-64 Linux or Blink runner is required")
    with tempfile.TemporaryDirectory(prefix="qq-x64-sret-copy-") as directory:
        check_narrow_option(args.qq.resolve(), args.objdump, runner, Path(directory))
        check_forward(args.qq.resolve(), args.objdump, runner, Path(directory))
        check_optional(args.qq.resolve(), runner, Path(directory))
        check_optional(args.qq.resolve(), runner, Path(directory), "--strip-traps")
        for words in (4, 17):
            check_case(args.qq.resolve(), args.objdump, runner, Path(directory), words)
    print("x86-64 aggregate returns copy directly and preserve bounds and cleanup")


if __name__ == "__main__":
    main()
