#!/usr/bin/env python3
"""Check exact ELF unwind ranges for stackless argument readers."""
import argparse
import os
from pathlib import Path
import re
import shutil
import tempfile

from direct_host import direct_runner, require_output, verified_artifact
from test_profile_elf import ROOT, check_index, debugger, run
from validate_bins import _objdump_cmd

COUNT = ("__qq_rt_args_len", "print_u(args_len())", 1)
ARG = ("__qq_rt_arg", "print_u(arg(n).len)", 2)
NAMES = {COUNT[0], ARG[0]}
CASES = {
    "both": ((COUNT, ARG), "2\n5\n2\n0\n21\n"),
    "count": ((COUNT,), "2\n2\n21\n"),
    "arg": ((ARG,), "5\n0\n21\n"),
    "environment": ((), "0\n0\n21\n"),
}
X64 = "x86_64-linux"
SYMBOL_MODES = (("--profile",), ("--release", "-g", "--strip-traps"))
REGS = {
    X64: ("r7 (rsp) ofs 8", "DW_CFA_offset: r16 (rip) at cfa-8"),
    "aarch64-linux": ("r31 (sp) ofs 0", "DW_CFA_same_value: r30 "),
    "riscv64-linux": ("r2 (sp) ofs 0", "DW_CFA_same_value: r1 "),
}


def fixture(readers):
    source = "sample(n uint) uses io:\n"
    source += "".join(f" {expr}\n" for _, expr, _ in readers)
    if not readers:
        source += ' if value=getenv("QQ_ARG_UNWIND_ABSENT"): print_u(value.len) else: print_u(0)\n'
    source += "\nmain() uses io:\n sample(1)\n sample(9)\n"
    # The user's function also needs a suffix in builds that omit the reader.
    return source + " print_u(__qq_rt_arg(4))\n\n__qq_rt_arg(n uint) uint: n+17\n"


def instructions(exe, *opts):
    dis = run(_objdump_cmd(), "-d", "--no-show-raw-insn", *opts, exe).stdout
    return [(int(pc, 16), op, operand.strip()) for pc, op, operand in re.findall(
        r"(?m)^\s*([\da-f]+):[ \t]+(\w+)\b([^\n]*)", dis)]


def ranges(exe, target, readers):
    if not readers:
        return {}
    code = instructions(exe, "--disassemble-symbols=sample")
    op = {X64: "callq", "aarch64-linux": "bl", "riscv64-linux": "jalr"}[target]
    indexes = [i for i, (_, name, _) in enumerate(code) if name == op]
    if len(indexes) != 2 * len(readers):
        raise AssertionError((exe, code))
    found = {}
    x64 = target == X64
    # Every argument call is followed by a print call. The arg reader has
    # separate returns for the present and absent values.
    for i, (name, _, count) in zip(indexes[::2], readers):
        pc, _, operand = code[i]
        if op != "jalr":
            start = int(operand.split()[0], 0)
        else:
            base, prev, hi = code[i - 1]
            if i == 0 or prev != "auipc" or pc != base + 4 or not hi.startswith("ra,"):
                raise AssertionError((exe, code))
            high = int(hi.split(",")[1], 0)
            if high >= 1 << 19:
                high -= 1 << 20
            low = int(operand.split("(")[0], 0)
            start = base + (high << 12) + low

        body = instructions(exe, f"--start-address={start:#x}", f"--stop-address={start + 128:#x}")
        returns = [pc for pc, op, _ in body if op == ("retq" if x64 else "ret")]
        if len(returns) < count:
            raise AssertionError((exe, body))
        found[name] = (start, returns[count - 1] + (1 if x64 else 4))
    return found


def inspect_symbols(exe, wanted):
    funcs = [row.split() for row in run("readelf", "-Ws", exe).stdout.splitlines() if " FUNC " in row]
    named = [(row[-1], int(row[1], 16), int(row[1], 16) + int(row[2])) for row in funcs if row[-1] in NAMES]
    expected = [(name, *span) for name, span in wanted.items()]
    aliases = [row[-1] for row in funcs if row[-1].startswith(f"{ARG[0]}$")]
    if sorted(named) != sorted(expected) or len(aliases) != 1:
        raise AssertionError((exe, named, expected, aliases))


def inspect(exe, target, wanted):
    # Both sampling targets reserve reader names. Only x64 currently emits the reader symbols.
    if target in (X64, "aarch64-linux"):
        inspect_symbols(exe, wanted if target == X64 else {})
    frames = run("readelf", "--debug-dump=frames", exe)
    if frames.stderr or "Contents of the .eh_frame section:" not in frames.stdout:
        raise AssertionError(frames)
    check_index(exe, run("readelf", "-SW", exe).stdout, frames.stdout)
    sp, ra = REGS[target]
    if f"DW_CFA_def_cfa: {sp}" not in frames.stdout or ra not in frames.stdout:
        raise AssertionError(frames)
    records = [(int(lo, 16), int(hi, 16), body.split()) for lo, hi, body in re.findall(
        r" FDE [^\n]* pc=([\da-f]+)\.\.([\da-f]+)\n((?:  [^\n]+\n)*)", frames.stdout)]
    for start, stop in wanted.values():
        overlaps = [(lo, hi, ops) for lo, hi, ops in records if lo < stop and start < hi]
        if len(overlaps) != 1 or overlaps[0][:2] != (start, stop) or set(overlaps[0][2]) - {"DW_CFA_nop"}:
            raise AssertionError((exe, start, stop, overlaps))


def unwind(exe, runner, wanted):
    with debugger(exe, runner, stdout="1\n0\n1\n0\n21\n") as (gdb, setup, start):
        breaks = [f"tbreak *{pc:#x}" for pc, _ in wanted.values()]
        commands = [*setup, *breaks, start, "bt 3", "continue", "bt 3", "continue"]
        output = run(gdb, "-nx", "-batch", "-iex", "set auto-load off", exe,
                     *(item for command in commands for item in ("-ex", command)), cwd=exe.parent)
    frames = re.findall(r"(?m)^#\d+\s+.*$", output.stdout)
    if len(frames) != 6:
        raise AssertionError(output)
    for i, name in enumerate(wanted):
        top, caller, main = frames[i * 3:i * 3 + 3]
        if (not re.search(rf"\b{re.escape(name)}\b", top) or "sample" not in caller
                or "args.qq:" not in caller or "main" not in main):
            raise AssertionError(output)


def check(qq, work, target):
    runner = direct_runner(target, ROOT)
    use_gdb = target == X64 and runner == () and shutil.which("gdb")
    for case, (readers, expected) in CASES.items():
        work.joinpath(case).mkdir(exist_ok=True)
        src = work / case / "args.qq"
        src.write_text(fixture(readers), encoding="utf-8")
        for i, flags in enumerate(SYMBOL_MODES):
            exe = src.with_name(f"{target}-{i}")
            receipt = exe.with_suffix(".json")
            run(qq, "build", *flags, "--verify-output", "--receipt", receipt, "-t", target, "-o", exe,
                src.name, cwd=src.parent)
            verified_artifact(receipt.read_bytes(), exe, target, True)
            wanted = ranges(exe, target, readers)
            inspect(exe, target, wanted)
            if runner is not None:
                result = run(*runner, exe, "value", cwd=src.parent)
                require_output(exe, result.returncode, result.stdout, result.stderr, expected)
            if case == "both" and use_gdb:
                unwind(exe, runner, wanted)
    print(f"PASS {target} exact argument unwind ranges" + (" and named GDB callers" if use_gdb else ""))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    os.environ.update(QQ_STD=str(ROOT / "std"), LC_ALL="C")
    os.environ.pop("QQ_ARG_UNWIND_ABSENT", None)
    with tempfile.TemporaryDirectory(prefix="qq_arg_unwind_") as folder:
        for target in REGS:
            check(args.qq.resolve(), Path(folder), target)


if __name__ == "__main__":
    main()
