#!/usr/bin/env python3
"""Check exact ELF unwind ranges for stackless argument readers."""
import argparse
import os
from pathlib import Path
import re
import tempfile

from direct_host import direct_runner
from test_profile_elf import ROOT, check_index, run
from validate_bins import _objdump_cmd

SOURCE = """sample(n uint) uses io:
 print_u(args_len())
 print_u(arg(n).len)

main() uses io:
 sample(1)
 sample(9)
"""
RESULT = "2\n5\n2\n0\n"
REGS = {"aarch64-linux": (31, 30), "riscv64-linux": (2, 1)}


def instructions(exe, *opts):
    dis = run(_objdump_cmd(), "-d", "--no-show-raw-insn", *opts, exe).stdout
    return [(int(pc, 16), op, operand.strip()) for pc, op, operand in re.findall(
        r"(?m)^\s*([\da-f]+):[ \t]+(\w+)\b([^\n]*)", dis)]


def ranges(exe, target):
    code = instructions(exe, "--disassemble-symbols=sample")
    op = "bl" if target == "aarch64-linux" else "jalr"
    indexes = [i for i, (_, name, _) in enumerate(code) if name == op]
    assert len(indexes) == 4, code
    starts = []
    for i in indexes[::2]:
        pc, _, operand = code[i]
        if op == "bl":
            starts.append(int(operand.split()[0], 0))
        else:
            start, prev, hi = code[i - 1]
            assert prev == "auipc" and pc == start + 4 and hi.startswith("ra,"), code
            high = int(hi.split(",")[1], 0)
            if high >= 1 << 19:
                high -= 1 << 20
            low = int(operand.split("(")[0], 0)
            starts.append(start + (high << 12) + low)

    result = []
    # arg() has separate returns for the present and absent values.
    for pc, count in zip(starts, (1, 2)):
        body = instructions(exe, f"--start-address={pc:#x}", f"--stop-address={pc + 128:#x}")
        returns = [pc for pc, op, _ in body if op == "ret"]
        assert len(returns) >= count, body
        result.append((pc, returns[count - 1] + 4))
    return result


def inspect(exe, target, wanted):
    frames = run("readelf", "--debug-dump=frames", exe)
    assert not frames.stderr and "Contents of the .eh_frame section:" in frames.stdout, frames
    check_index(exe, run("readelf", "-SW", exe).stdout, frames.stdout)
    sp, ra = REGS[target]
    assert f"DW_CFA_def_cfa: r{sp} (sp) ofs 0" in frames.stdout, frames
    assert f"DW_CFA_same_value: r{ra} " in frames.stdout, frames
    records = [(int(lo, 16), int(hi, 16), body.split()) for lo, hi, body in re.findall(
        r" FDE [^\n]* pc=([\da-f]+)\.\.([\da-f]+)\n((?:  [^\n]+\n)*)", frames.stdout)]
    for start, stop in wanted:
        overlaps = [(lo, hi, ops) for lo, hi, ops in records if lo < stop and start < hi]
        assert len(overlaps) == 1 and overlaps[0][:2] == (start, stop), (exe, start, stop, overlaps)
        assert all(op == "DW_CFA_nop" for op in overlaps[0][2]), overlaps


def check(qq, work, target):
    src, exe = work / "args.qq", work / target
    src.write_text(SOURCE, encoding="utf-8")
    run(qq, "build", "--profile", "--verify-output", "-t", target, "-o", exe, src.name, cwd=work)
    inspect(exe, target, ranges(exe, target))
    runner = direct_runner(target, ROOT)
    if runner is not None:
        result = run(*runner, exe, "value", cwd=work)
        assert (result.stdout, result.stderr) == (RESULT, ""), result
    print(f"PASS {target} exact args_len() and arg() unwind ranges")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    os.environ.update(QQ_STD=str(ROOT / "std"), LC_ALL="C")
    with tempfile.TemporaryDirectory(prefix="qq_arg_unwind_") as folder:
        for target in REGS:
            check(args.qq.resolve(), Path(folder), target)


if __name__ == "__main__":
    main()
