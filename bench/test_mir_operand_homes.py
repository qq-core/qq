#!/usr/bin/env python3
"""Check that x86-64 MIR subtraction can reuse its dying left register."""

import argparse
from pathlib import Path
import re
import tempfile

from direct_host import direct_runner
from test_shared_mir import ROOT, run


SOURCE = "sub_pair(a,b,c,d uint) uint: (c-a)^(d-b)\n"


def check_body(directory: Path, assembly: str) -> None:
    asm, obj = directory / "sub-pair.s", directory / "sub-pair.o"
    asm.write_text(assembly)
    run("clang", "-c", asm, "-o", obj)
    dump = run("objdump", "-d", "--no-show-raw-insn", "--disassemble=f0", obj)
    insns = re.findall(r"^\s*[0-9a-f]+:\s+(\w+)[ \t]*([^\n]*)", dump, re.M)
    names = [op for op, _ in insns]
    copies = [regs for op, regs in insns if op == "mov" and re.fullmatch(r"%r\w+,%r\w+", regs.strip())]
    if "sub" not in names or names[names.index("sub"):names.index("sub") + 3] != ["sub", "sub", "xor"] or len(copies) > 1:
        raise ValueError(f"Expected two consecutive subtractions followed by xor with no operand copies\n{dump}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if direct_runner("x86_64-linux", ROOT) != ():
        print("MIR operand homes require a native x86-64 Linux host")
        return
    with tempfile.TemporaryDirectory(prefix="qq_mir_operand_homes_") as directory:
        tmp = Path(directory)
        source = tmp / "sub-pair.qq"
        source.write_text(SOURCE)
        driver = tmp / "mir-x64"
        run(args.qq.resolve(), "build", "--release", "--verify-output", "-t", "x86_64-linux",
            "-o", driver, ROOT / "selfhost/mir/mir_x64.qq")
        check_body(tmp, run(driver, source, 4))
    print("x86-64 MIR reused both dying subtraction operands")


if __name__ == "__main__":
    main()
