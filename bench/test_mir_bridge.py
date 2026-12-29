#!/usr/bin/env python3
"""Execute the same record projection on both sides of the x86-64 register argument limit."""
import argparse
from pathlib import Path
import re
import tempfile

from direct_host import direct_runner
from test_shared_mir import ROOT, run
from torture_output import diff_lines, run_cmd

TARGET = "x86_64-linux"


def program(slot):
    # A function pointer keeps the callee out of the caller. Only score can use MIR.
    params = [f"{name} uint" for name in "abcdefgh"]
    types = ["uint"] * len(params)
    args = [f"i+{n}" for n in range(1, len(params) + 1)]
    params.insert(slot, "p Pair")
    types.insert(slot, "Pair")
    args.insert(slot, "Pair{i&1!=0,i+31,i*7}")
    return f"""struct Pair: take bool,x,y uint
score({','.join(params)}) uint:
 x=if p.take: p.x*19+p.y else: p.x+p.y*3
 x+a+2*b+3*c+4*d+5*e+6*f+7*g+8*h
main() uses io:
 f fn({','.join(types)}) uint=score
 for i..16:
  print_u(f({','.join(args)}))
"""


def expected(i):
    x, y = i + 31, i * 7
    projection = x * 19 + y if i & 1 else x + y * 3
    # Distinct increasing weights make every permutation of the scalar arguments observable.
    return projection + sum((i + n) * n for n in range(1, 9))


def check(qq, runner, folder, slot):
    folder = folder.resolve()
    src = folder / f"slot{slot}.qq"
    src.write_text(program(slot), encoding="utf-8")
    reference = "".join(f"{expected(i)}\n" for i in range(16))
    flags = ("build", "--release", "-t", TARGET, "--verify-output")
    mir = folder / f"mir{slot}"
    cmd = [str(qq), *flags, "--mir", "--timings", "-o", str(mir), str(src)]
    rc, out, err, expired = run_cmd(cmd, 90, ROOT)
    # Correct output from a silent fallback would leave the bridge untested.
    if rc or expired or out or re.findall(r"^mir: (\d+) functions?$", err, re.M) != ["1"]:
        raise ValueError(f"{src.name} expected one MIR body, exit={rc} timeout={expired}\n{out}{err}")
    direct = folder / f"direct{slot}"
    native = folder / f"native{slot}"
    run(qq, *flags, "-o", direct, src)
    run(qq, "build", "--release", "-t", "native", "-o", native, src)
    for label, cmd in (("mir", (*runner, mir)), ("direct", (*runner, direct)), ("native", (native,))):
        actual = run(*cmd)
        if actual != reference:
            raise ValueError("\n".join(diff_lines(src.name, reference, label, actual)))


def check_ctz(qq, runner, folder):
    src = folder / "ctz.qq"
    src.write_text('''probe(x,a,b,k uint) uint: ctz(x)+(ctz(x^k)<<7)+(x>>k)+a+b
checked(x,d uint) uint: ctz(x/d)
main() uses io:
 f fn(uint,uint,uint,uint) uint=probe
 g fn(uint,uint) uint=checked
 if arg(1)=="trap":
  print_u(g(1,arg(2).len))
  return
 for i..65:
  x=if i==64: 0 else: 1<<i
  print_u(f(x,i,17,0))
  print_u(f(0,i,19,x))
  print_u(f(x,i,23,x))
  print_u(g(x,1))
''', encoding="utf-8")
    reference = []
    for i in range(65):
        x = 0 if i == 64 else 1 << i
        reference.extend((i * 130 + x + 17, 83 + i * 129, 8215 + 2 * i + (x >> (x & 63)), i))
    expected = "".join(f"{n}\n" for n in reference)
    flags = ("build", "--release", "-t", TARGET, "--verify-output")
    for mode, opts in (("direct", ()), ("mir", ("--mir",)), ("stripped", ("--mir", "--strip-traps"))):
        exe = folder / f"ctz-{mode}"
        args = [str(qq), *flags, *opts, "--timings", "-o", str(exe), str(src)]
        rc, out, err, expired = run_cmd(args, 90, ROOT)
        count = 2 if opts else 0
        selected = [str(count)] if opts else []
        if rc or expired or out or re.findall(r"^mir: (\d+) functions?$", err, re.M) != selected:
            raise ValueError(f"{exe.name} expected {count} MIR bodies, exit={rc} timeout={expired}\n{out}{err}")
        actual = run(*runner, exe)
        if actual != expected:
            raise ValueError("\n".join(diff_lines(src.name, expected, mode, actual)))
        trap = "qq trap 0x10\n" if mode == "stripped" else "qq trap 0x10 (div0) at ctz.qq:2\n"
        result = run_cmd([*runner, str(exe), "trap"], 10, ROOT)
        if result != (1, "", trap, False):
            raise ValueError(f"{exe.name} expected exact division trap, got {result!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-execution", action="store_true")
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        if args.require_execution:
            parser.error("x86-64 MIR bridge needs a Linux runner")
        print("SKIP x86-64 MIR bridge needs a Linux runner")
        return
    with tempfile.TemporaryDirectory(prefix="qq_mir_bridge_") as folder:
        for slot in (5, 6):
            check(args.qq.resolve(), runner, Path(folder), slot)
        check_ctz(args.qq.resolve(), runner, Path(folder))
    print("MIR, direct and C11 agree for register and stack record arguments")
    print("MIR and direct agree for 260 trailing-zero results and exact division traps")


if __name__ == "__main__":
    main()
