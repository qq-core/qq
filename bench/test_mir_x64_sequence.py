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


def check(qq, runner, folder, saved, release):
    folder.mkdir()
    src = folder / "chain.qq"
    source, expected = fixture(saved)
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
        # Six values cannot survive in the five available nonvolatile homes.
        count = [str(int(saved < 6))] if preview else []
        if re.findall(r"^mir: (\d+) functions?$", err, re.M) != count:
            raise ValueError(f"{folder.name} {label} expected selections {count}\n{err}")
        outputs.append(exe.read_bytes())
        receipts.append(receipt.read_bytes())
        verified_artifact(receipts[-1], exe, TARGET, release)
        got = run(*runner, exe)
        if got != expected:
            raise ValueError("\n".join(diff_lines(folder.name, expected, label, got)))
    if saved == 6 and (outputs[0] != outputs[1] or receipts[0] != receipts[1]):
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
        for release in (False, True):
            for saved in range(7):
                check(args.qq.resolve(), runner, Path(tmp) / f"{saved}-saved-release-{release}", saved, release)
    print("MIR call sequences match direct x86-64 with zero to five saved values and keep the six-value fallback")


if __name__ == "__main__":
    main()
