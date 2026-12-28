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
    print("MIR, direct and C11 agree for register and stack record arguments")


if __name__ == "__main__":
    main()
