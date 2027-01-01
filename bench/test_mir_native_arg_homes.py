#!/usr/bin/env python3
"""Check native MIR argument loads and x86-64 subtraction register reuse."""
import argparse
from pathlib import Path
import re
import tempfile

from direct_host import direct_runner
from mir_driver import ROOT, build_host_driver, run
from validate_bins import _objdump_cmd


# The first two instructions load the uint arguments from the ABI argument
# array into the first two assigned registers. There is no intervening copy.
LOADS = (
    ("x64", ".byte", (0x4C, 0x8B, 0x06, 0x4C, 0x8B, 0x4E, 0x08)),  # r8, r9 from rsi
    ("a64", ".long", (0xF9400024, 0xF9400425)),  # x4, x5 from x1
    ("rv64", ".long", (0x0005B703, 0x0085B783)),  # a4, a5 from a1
)


def encoded(assembly, directive):
    return tuple(int(word) for line in assembly.splitlines() if line.startswith(directive + " ")
                 for word in line.split(" ", 1)[1].split(","))


def check_subtraction(directory: Path, driver: Path) -> None:
    source = directory / "sub-pair.qq"
    source.write_text("sub_pair(a,b,c,d uint) uint: (c-a)^(d-b)\n", encoding="utf-8")
    asm, obj = directory / "sub-pair.s", directory / "sub-pair.o"
    asm.write_text(run(driver, source, 4), encoding="utf-8")
    run("clang", "-c", asm, "-o", obj)
    tool = _objdump_cmd()
    symbol = "--disassemble-symbols=f0" if "llvm" in Path(tool).name else "--disassemble=f0"
    dump = run(tool, "-d", "--no-show-raw-insn", symbol, obj)
    insns = re.findall(r"^\s*[0-9a-f]+:\s+(\w+)[ \t]*([^\n]*)", dump, re.M)
    names = [op.removesuffix("q") for op, _ in insns]
    copies = [regs for op, regs in insns if op in ("mov", "movq") and re.fullmatch(r"%r\w+,\s*%r\w+", regs.strip())]
    start = names.index("sub") if "sub" in names else len(names)
    if names[start:start + 3] != ["sub", "sub", "xor"] or len(copies) > 1:
        raise ValueError(f"Expected two consecutive subtractions followed by xor with no operand copies\n{dump}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if direct_runner("x86_64-linux", ROOT) != ():
        print("Native MIR drivers require an x86-64 Linux host")
        return
    with tempfile.TemporaryDirectory(prefix="qq_mir_native_arg_homes_") as td:
        tmp = Path(td)
        source = tmp / "sum.qq"
        source.write_text("f(a,b uint) uint: a+b\n", encoding="utf-8")
        for arch, directive, prefix in LOADS:
            driver = tmp / arch
            build_host_driver(args.qq.resolve(), driver, ROOT / f"selfhost/mir/mir_{arch}.qq")
            actual = encoded(run(driver, source, 2), directive)[:len(prefix)]
            if actual != prefix:
                raise ValueError(f"{arch} expected consecutive argument loads {prefix!r}, got {actual!r}")
            print(f"{arch} emitted two direct argument loads")
        check_subtraction(tmp, tmp / "x64")
    print("x86-64 MIR reused both dying subtraction operands")


if __name__ == "__main__":
    main()
