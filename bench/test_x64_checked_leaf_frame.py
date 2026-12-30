#!/usr/bin/env python3
"""Check the call frame boundary for x86-64 leaves with runtime checks."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

from direct_host import direct_runner, require_output, verified_artifact
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-linux"
SOURCE = """\
struct Row: words uint[4]

read(row const *Row,i uint) uint: row.words[i]
read_again(row const *Row,i uint) uint: row.words[i]+1
divide(n,d uint) uint: n/d
required(n,d uint) uint req n/d!=12: n+d
add(n,d uint) uint: n+d
call_required(n,d uint) uint: required(n,d)

main() uses io:
 n=args_len() - 1
 row=Row{words=[4,7,11,13]}
 if n < 6||n==11:
  f=if n > 4: read_again else: read
  print_u(f(&row,if n==11: 0 else: n))
  return
 f=if n < 8: divide elif n < 10||n==12: call_required else: add
 print_u(f(24,if n==12: 0 else: n - 6))
"""
SUCCESSES = {0: 4, 1: 7, 2: 11, 3: 13, 7: 24, 9: 27, 10: 28, 11: 5}
TRAPS = {4: (5, "bounds", 3), 5: (5, "bounds", 4), 6: (16, "div0", 5), 8: (2, "req", 6), 12: (16, "div0", 6)}


def run(*args, check=True):
    result = subprocess.run(args, capture_output=True, timeout=45)
    if check and result.returncode:
        raise AssertionError(f"{args[0]} exited with {result.returncode}\n{result.stderr.decode(errors='replace')}")
    return result


def check_code(objdump, exe):
    asm = run(objdump, "-d", "-M", "intel", "-j", ".text", exe).stdout.decode()
    # Each checked function is called indirectly and remains outside the inliner.
    bodies = re.split(r"(?m)^.*\bretq?\s*$", asm, maxsplit=4)
    if len(bodies) != 5:
        raise AssertionError("expected four complete function bodies")
    for code, opcode in zip(bodies[:3], ("jae", "jae", "je")):
        if not re.search(rf"\b{opcode}\s+", code):
            raise AssertionError(f"missing {opcode} in checked leaf\n{code}")
        if re.search(r"\b(?:pushq?\s+rbp|callq?)\b", code):
            raise AssertionError(f"unexpected frame or call in checked leaf\n{code}")
    required = bodies[3]
    if not re.search(r"\bpushq?\s+rbp\b.*\bmovq?\s+rbp,\s*rsp\b", required, re.S):
        raise AssertionError(f"missing frame around precondition call\n{required}")
    if not re.search(r"\bje\s+.*\be8\s+(?:[0-9a-f]{2}\s+){4}callq?\s+", required, re.S):
        raise AssertionError(f"expected a zero check before the precondition call\n{required}")


def check_outcomes(runner, exe, stripped):
    for n, value in SUCCESSES.items():
        r = run(*runner, exe, *["x"] * n)
        require_output(f"checked leaf {n}", r.returncode, r.stdout, r.stderr, f"{value}\n".encode())
    for n, (code, reason, line) in TRAPS.items():
        expected = f"qq trap 0x{code:02x}"
        if not stripped:
            expected += f" ({reason}) at checked_leaf.qq:{line}"
        r = run(*runner, exe, *["x"] * n, check=False)
        if (r.returncode, r.stdout, r.stderr) != (1, b"", (expected + "\n").encode()):
            raise AssertionError((n, expected, r))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--objdump", default=_objdump_cmd())
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    os.environ["QQ_STD"] = str(ROOT / "std")
    with tempfile.TemporaryDirectory(prefix="qq-x64-checked-leaf-") as directory:
        folder = Path(directory)
        src = folder / "checked_leaf.qq"
        src.write_text(SOURCE, encoding="utf-8")
        for stripped in (False, True):
            exe = folder / ("stripped" if stripped else "release")
            opts = ("--strip-traps",) if stripped else ()
            receipt = run(args.qq.resolve(), "build", "--release", "--verify-output", "--receipt", "-",
                          "-t", TARGET, "-o", exe, src, *opts).stdout
            verified_artifact(receipt, exe, TARGET, True)
            if runner is not None:
                check_outcomes(runner, exe, stripped)
            check_code(args.objdump, exe)
    print("PASS conditional traps in frameless x86-64 leaves and a framed precondition call")


if __name__ == "__main__":
    main()
