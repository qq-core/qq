#!/usr/bin/env python3
"""Check right operands that stay live across x86-64 MIR arithmetic."""

import argparse
import operator
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner
from mir_driver import ROOT, build_x64

TARGET = "x86_64-linux"
MASK = (1 << 64) - 1
OPS = {
    "sub": ("-", operator.sub),
    "shl": ("<<", lambda a, b: a << (b & 63)),
    "shr": (">>", lambda a, b: a >> (b & 63)),
    "div": ("/", operator.floordiv),
    "rem": ("%", operator.mod),
}


def program(words, name):
    op, _ = OPS[name]
    params = ",".join(f"a{j}" for j in range(words))
    types = ",".join(["uint"] * words)
    tail = "+".join(f"a{j}*{2*j+3}" for j in range(words))
    args = [f"(i*{2*j+3})^{1103515245*(j+1)}" for j in range(words)]
    # Keep the right operand live through the final weighted sum.
    args[-3:] = ["x", "x^right", f"({args[-1]})^((i&1)<<63)"]
    division = name in ("div", "rem")
    zero = f"\n if arg(1).len!=0: print_u(f({','.join(['3'] * words)}))" if division else ""
    return f"""kernel({params} uint) uint:
 rhs=a{words-3}^a{words-2}
 q=a{words-1}{op}rhs
 q^(({tail})+(rhs*79)+17)
main() uses io mem:
 f fn({types}) uint=kernel{zero}
 print_u(f as uint)
 for i..130:
  x=(i*{2*words-3})^{1103515245*(words-2)}
  y=(i*{2*words-1})^{1103515245*(words-1)}
  right=if i<5: i+62 else: (x^y)|1
  if i==5: right={int(division)}
  print_u(f({','.join(args)}))
"""


def expected(words, name):
    _, op = OPS[name]
    rows = []
    for i in range(130):
        args = [(i * (2*j + 3)) ^ (1103515245 * (j + 1)) for j in range(words)]
        right = ((args[-3] ^ args[-2]) | 1)
        if i < 5:
            right = i + 62
        elif i == 5:
            right = int(name in ("div", "rem"))
        args[-2] = args[-3] ^ right
        args[-1] ^= (i & 1) << 63
        tail = sum(arg * (2*j + 3) for j, arg in enumerate(args))
        rows.append((op(args[-1], right) ^ (tail + 79 * right + 17)) & MASK)
    return "".join(f"{value}\n" for value in rows)


def run(cmd, timeout=90):
    return subprocess.run(cmd, cwd=ROOT, env=dict(os.environ, QQ_STD=os.environ.get("QQ_STD", str(ROOT / "std"))),
                          text=True, capture_output=True, timeout=timeout, check=False)


def check(qq, runner, folder, words, name, release):
    profile = "release" if release else "checked"
    label = f"{name}_{words}_{profile}"
    src = folder / f"{label}.qq"
    src.write_text(program(words, name), encoding="utf-8")
    reference = expected(words, name)
    direct, mir = folder / f"{label}_direct", folder / f"{label}_mir"
    _, selected = build_x64(qq, src, direct, mir, release=release)
    if selected != 1 and not (release and selected == 0):
        raise ValueError(f"{mir.name} unexpected MIR count {selected}")
    for exe in (direct, mir):
        result = run([*runner, exe], timeout=10)
        address, _, rows = result.stdout.partition("\n")
        if result.returncode or result.stderr or not address.isdecimal() or address == "0" or rows != reference:
            actual = rows.splitlines()
            line = next((i for i, row in enumerate(reference.splitlines())
                         if i >= len(actual) or actual[i] != row), len(actual))
            raise ValueError(f"{exe.name} disagrees with the arithmetic reference at row {line + 1}\n{result.stderr}")
        if name in ("div", "rem"):
            trap = run([*runner, exe, "zero"], timeout=10)
            diagnostic = "qq trap 0x10" + (f" (div0) at {src.name}:3" if release else "") + "\n"
            if (trap.returncode, trap.stdout, trap.stderr) != (1, "", diagnostic):
                raise ValueError(f"{exe.name} did not report the expected division trap\n{trap.stderr}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-execution", action="store_true")
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        if args.require_execution:
            parser.error("x86-64 MIR spills require a Linux runner")
        print("SKIP x86-64 MIR spills require a Linux runner")
        return
    with tempfile.TemporaryDirectory(prefix="qq_mir_x64_spills_") as folder:
        root = Path(folder).resolve()
        # The wider checked case leaves two distinct values spilled at the operator.
        for words, release in ((15, False), (12, False), (12, True)):
            for name in OPS:
                check(args.qq.resolve(), runner, root, words, name, release)
    print("Verified ordinary and MIR x86-64 arithmetic agree with 1,950 reference results and six trap pairs")


if __name__ == "__main__":
    main()
