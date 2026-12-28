#!/usr/bin/env python3
"""Run x86-64 MIR call sequences across the nonvolatile register limit."""
import argparse
from pathlib import Path
import re
import tempfile

from direct_host import direct_runner, verified_artifact
from test_shared_mir import ROOT, run
from torture_output import diff_lines, run_cmd

TARGET = "x86_64-linux"
MASK = (1 << 64) - 1
BODIES = """struct Counter: n uint
Counter.bump(a,b,c,d,e uint):
 x=a*7+b*11+c*13+d*17+e*19
 for j..(a&3)+2:
  n=n*3+x+j
Counter.total(a,b,c,d,e uint) uint:
 x=a*43+b*41+c*37+d*31+e*29
 for j..(e&3)+2:
  n=n*5+x+j
 n
"""
FINISH = """finish(x uint) uint:
 p=Counter{101}
 p.bump(7,x,11,13,19)
 p.n
"""


def update(n, args, weights, factor, count):
    change = sum(a * w for a, w in zip(args, weights, strict=True))
    for j in range(count):
        n = (n * factor + change + j) & MASK
    return n


def bump(n, args):
    return update(n, args, (7, 11, 13, 17, 19), 3, (args[0] & 3) + 2)


def fixture(saved):
    # The first call rotates all five ordinary inputs. Later calls use a
    # different subset of the original values, held across that call.
    second = [3, 5, 11, 13, 19]
    last = [40, 42, 48, 50, 56]
    for i, name in enumerate("abcde"[:max(0, saved - 1)]):
        second[i] = name
        last[(i + 3) % 5] = name
    middle = ",".join(map(str, second))
    final = ",".join(map(str, last))
    tail = f"p.bump({middle})\n p.total({final})" if saved else "finish(17)"
    source = BODIES + ("" if saved else FINISH) + f"""work(p *Counter,a,b,c,d,e uint) uint:
 p.bump(b,c,d,e,a)
 {tail}
main() uses io:
 f fn(*Counter,uint,uint,uint,uint,uint) uint=work
 for i..64:
  p=Counter{{i*101+17}}
  n=f(&p,i*7+1,i*11+3,i*13+5,i*17+7,i*19+9)
  print_u(n)
  print_u(p.n+((i*7+1)<<7))
"""
    expected = []
    for i in range(64):
        args = [i * k + c for k, c in zip((7, 11, 13, 17, 19), (1, 3, 5, 7, 9), strict=True)]
        values = dict(zip("abcde", args, strict=True))
        n = bump(i * 101 + 17, args[1:] + args[:1])
        if saved:
            n = bump(n, [values.get(a, a) for a in second])
            end = [values.get(a, a) for a in last]
            n = update(n, end, (43, 41, 37, 31, 29), 5, (end[4] & 3) + 2)
        result = n if saved else bump(101, (7, 17, 11, 13, 19))
        expected += [str(result), str((n + (args[0] << 7)) & MASK)]
    return source, "\n".join(expected) + "\n"


def signed(n, width):
    value = n & ((1 << width) - 1)
    return value - (1 << width) if value >> (width - 1) else value


def fold(n, base, values):
    for value in values:
        n = (n * base + value) & MASK
    return n


def typed_fixture(pressure):
    # The pointer, signed arguments, word and bool need five saved homes.
    # Forwarding the byte instead of a literal needs a sixth at the first call.
    source = """struct Counter: n uint

first(p *Counter,a i8,k i16,b byte,w word,q bool) uses io:
 p.n=p.n*31+(a as uint)
 p.n=p.n*31+(k as uint)
 p.n=p.n*31+(b as uint)
 p.n=p.n*31+(w as uint)
 p.n=p.n*31+(q as uint)
 print_u(p.n)

second(p *Counter,w word,b byte,k i16,a i8,q bool) uses io:
 p.n=p.n*41+(w as uint)
 p.n=p.n*41+(b as uint)
 p.n=p.n*41+(k as uint)
 p.n=p.n*41+(a as uint)
 p.n=p.n*41+(q as uint)
 print_u(p.n)

finish(p *Counter,k i16,q bool,a i8,w word) i16 uses io:
 p.n=p.n*53+(k as uint)
 p.n=p.n*53+(q as uint)
 p.n=p.n*53+(a as uint)
 p.n=p.n*53+(w as uint)
 print_u(p.n)
 p.n as i16

relay(p *Counter,a i8,k i16,b byte,w word,q bool) i16 uses io:
 first(q=q,w=w,b=b,k=k,a=a,p=p)
 second(q=q,a=-7,k=k,b={operand},w=w,p=p)
 finish(w=w,a=a,q=q,k=k,p=p)

main() uses io mem:
 f=relay
 for i..64:
  p=Counter{n=i*87+19}
  a=(i*97+128) as i8
  k=(i*7157+32768) as i16
  b=(i*137+255) as byte
  w=(i*719801+4294967295) as word
  q=i%2==0
  print_u(f(&p,a,k,b,w,q) as uint)
  print_u(p.n)
""".replace("{operand}", "b" if pressure else "255")
    expected = []
    for i in range(64):
        a = signed(i * 97 + 128, 8)
        k = signed(i * 7157 + 32768, 16)
        b = (i * 137 + 255) & 0xff
        w = (i * 719801 + 4294967295) & 0xffffffff
        q = int(i % 2 == 0)
        n = fold(i * 87 + 19, 31, (a, k, b, w, q))
        m = fold(n, 41, (w, b if pressure else 255, k, -7, q))
        total = fold(m, 53, (k, q, a, w))
        expected.extend((n, m, total, signed(total, 16) & MASK, total))
    return source, "".join(f"{value}\n" for value in expected)


def projected_fixture(limit=False, load=False):
    # Five values survive the first call. Preserve the original root both
    # as an operand and across two different inline receiver adjustments.
    receiver = "p.loaded" if load else "p.part.left"
    extra_type = ",e" if limit else ""
    extra_arg = ",i*31+13" if limit else ""
    middle = "e" if limit else "a"
    source = f"""struct Cell: n uint
struct Part:
 left Cell
 padding uint[16]
 right Cell
struct Hub: guard uint,part Part,loaded const *Cell
Cell.log(p const *Hub,a,b,c,d uint) uses io:
 x=n^p.guard
 for j..(a&3)+7: x=x*11+(j^b)+c*3+d*5
 print_u(x)
Hub.observe(a,b,c,d uint) uses io:
 x=guard^part.right.n
 for j..(a&3)+9: x=x*13+(j^b)+c*7+d*11
 print_u(x)
Cell.finish(p const *Hub,a,b,c,d uint) uint:
 x=n^p.guard
 for j..(a&3)+11: x=x*17+(j^b)+c*13+d*19
 x
relay(a,b,c,d{extra_type} uint,p const *Hub) uint uses io:
 {receiver}.log(p,d,b,a,c)
 p.observe({middle},c,b,d)
 p.part.right.finish(p,b,d,c,a)
main() uses io:
 invoke=relay
 for i..48:
  separate=Cell{{i*79+19}}
  p=Hub{{guard=i*97+7 part=Part{{left=Cell{{i*53+5}} right=Cell{{i*29+11}}}} loaded=&separate}}
  print_u(invoke(i*7+1,i*11+3,i*17+5,i*23+9{extra_arg},&p))
"""
    expected = []
    for i in range(48):
        a, b, c, d, e = i * 7 + 1, i * 11 + 3, i * 17 + 5, i * 23 + 9, i * 31 + 13
        head, left, right = i * 97 + 7, i * 53 + 5, i * 29 + 11
        cases = (
            ((i * 79 + 19 if load else left) ^ head, (d, b, a, c), 7, 11, 3, 5),
            (head ^ right, (e if limit else a, c, b, d), 9, 13, 7, 11),
            (right ^ head, (b, d, c, a), 11, 17, 13, 19),
        )
        for x, (arg, y, z, w), count, factor, k, l in cases:
            for j in range((arg & 3) + count):
                x = (x * factor + (j ^ y) + z * k + w * l) & MASK
            expected.append(x)
    return source, "".join(f"{value}\n" for value in expected)


def check(qq, runner, folder, source, expected, selected, release):
    folder.mkdir()
    src = folder / "chain.qq"
    src.write_text(source, encoding="utf-8")
    flags = ["--release"] if release else []
    outputs, receipts = [], []
    for label in ("direct", "mir"):
        exe = folder / label
        receipt = folder / f"{label}.json"
        preview = ["--mir", "--timings"] if label == "mir" else []
        cmd = [qq, "build", *flags, "-t", TARGET, "--verify-output", "--receipt", receipt, *preview, "-o", exe, src]
        rc, out, err, expired = run_cmd(list(map(str, cmd)), 90, ROOT)
        if rc or expired or out:
            raise ValueError(f"{folder.name} {label} exit={rc} timeout={expired}\n{out}{err}")
        count = [str(selected)] if preview else []
        if re.findall(r"^mir: (\d+) functions?$", err, re.M) != count:
            raise ValueError(f"{folder.name} {label} expected selections {count}\n{err}")
        outputs.append(exe.read_bytes())
        receipts.append(receipt.read_bytes())
        verified_artifact(receipts[-1], exe, TARGET, release)
        got = run(*runner, exe)
        if got != expected:
            raise ValueError("\n".join(diff_lines(folder.name, expected, label, got)))
    if not selected and (outputs[0] != outputs[1] or receipts[0] != receipts[1]):
        raise ValueError(f"{folder.name} changed the direct fallback")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-execution", action="store_true")
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        if args.require_execution:
            parser.error("x86-64 MIR sequences need a Linux runner")
        print("SKIP x86-64 MIR sequences need a Linux runner")
        return
    with tempfile.TemporaryDirectory(prefix="qq_mir_x64_sequence_") as tmp:
        root = Path(tmp).resolve()
        for release in (False, True):
            for saved in range(7):
                check(args.qq.resolve(), runner, root / f"{saved}-saved-release-{release}",
                      *fixture(saved), int(saved < 6), release)
            for pressure in (False, True):
                check(args.qq.resolve(), runner, root / f"typed-{pressure}-release-{release}",
                      *typed_fixture(pressure), int(not pressure), release)
            for label, limit, load in (("projected", False, False), ("projected-limit", True, False),
                                       ("projected-load", False, True)):
                check(args.qq.resolve(), runner, root / f"{label}-release-{release}",
                      *projected_fixture(limit, load), int(not (limit or load)), release)
    print("Verified MIR call sequences match direct x86-64 and keep the six-value fallback")


if __name__ == "__main__":
    main()
