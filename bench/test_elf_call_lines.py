#!/usr/bin/env python3
"""Check source attribution of x86-64 Linux calls in optimized ELF."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from direct_host import direct_runner, verified_artifact
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-linux"
SOURCE = """first(n uint) uint uses io:
 print_u(n+10)
 n+2

second(n uint) uint:
 if n!=0: return n+3
 6

record(x,y uint) uint uses io:
 print_u(y)
 x+y

blend(n uint,f fn(uint) uint) uint uses io:
 v=record(
  first(n),
  f(n)
 )
 v+9

main() uses io state:
 print_u(blend(args_len(),second))
 print_u(replace(args_len()))
 print_u(closed)

mut closed=0

struct Resource: n uint
Resource.close() uses state:
 closed=closed*10+n

owned(n uint) Resource: Resource{n}

touch(n uint) uint uses io:
 print_u(n+40)
 n+1

observe(n uint) uses io state:
 print_u(n+50)
 closed=closed*10+3

replace(n uint) uint uses io state:
 r=owned(n)
 if n!=0:
  r=(
   owned(touch(n))
  )
 defer:
  observe(n)
 return (
  touch(r.n)
 )
"""
RESULT = "11\n4\n16\n41\n42\n51\n3\n132\n"


def require(condition, details):
    if not condition:
        raise ValueError(details)


def run(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=True, timeout=60)


def instructions(exe, symbol):
    tool = _objdump_cmd()
    option = "--disassemble-symbols" if Path(tool).name.startswith("llvm-objdump") else "--disassemble"
    dis = run(tool, "-d", "--no-show-raw-insn", f"{option}={symbol}", exe).stdout
    return [(int(pc, 16), op, arg) for pc, op, arg in
            re.findall(r"(?m)^\s*([\da-f]+):[ \t]+(\w+)\b([^\n]*)", dis)]


def locations(exe, pcs):
    return run("addr2line", "-s", "-e", exe, *(hex(pc) for pc in pcs)).stdout.splitlines()


def check_calls(exe):
    insns = instructions(exe, "blend")
    calls = [(pc, arg) for pc, op, arg in insns if op in ("call", "callq")]
    require(len(calls) == 3, ("blend calls", calls))
    require("<first>" in calls[0][1] and "<" not in calls[1][1] and "<record>" in calls[2][1], calls)
    require(insns[-1][1] in ("ret", "retq"), insns[-1:])
    pcs = [pc for pc, _ in calls]
    actual = locations(exe, [*pcs, insns[-1][0]])
    expected = ["calls.qq:15", "calls.qq:16", "calls.qq:14", "calls.qq:18"]
    require(actual == expected, ("nested call lines", actual, expected))
    return pcs


def check_cleanups(exe):
    names = ("touch", "Resource.close", "touch", "observe", "Resource.close")
    calls = [(pc, match[1]) for pc, op, arg in instructions(exe, "replace") if op in ("call", "callq")
             if (match := re.search(r"<([^>]+)>", arg)) and match[1] in names]
    require([name for _, name in calls] == list(names), calls)
    markers = ("   owned(touch(n))", "  r=(", "  touch(r.n)", "  observe(n)", " return (")
    expected = [f"calls.qq:{SOURCE.splitlines().index(stmt) + 1}" for stmt in markers]
    actual = locations(exe, [pc for pc, _ in calls])
    require(actual == expected, ("cleanup call lines", actual, expected))


def check_breakpoints(exe, pcs, gdb):
    commands = ["set disable-randomization off", "break calls.qq:15", "break calls.qq:16", "run",
                'printf "call-pc=%lx\\n", (unsigned long)$pc', "stepi", "bt 2", "continue",
                'printf "call-pc=%lx\\n", (unsigned long)$pc', "stepi", "bt 2", "continue"]
    result = run(gdb, "-nx", "-batch", "-iex", "set auto-load off", exe,
                 *(arg for cmd in commands for arg in ("-ex", cmd)), cwd=exe.parent)
    stopped = [int(pc, 16) for pc in re.findall(r"call-pc=([\da-f]+)", result.stdout)]
    callers = re.findall(r"(?m)^#1 .*\bblend\b.*\bcalls\.qq:(\d+)\b", result.stdout)
    require(stopped == pcs[:2] and callers == ["15", "16"], result.stdout)
    require(re.search(r"\[Inferior .* exited normally\]", result.stdout), result.stdout)


def build(qq, source, exe, flags):
    built = run(qq, "build", "-t", TARGET, *flags, "--verify-output", "--receipt", "-", "-o", exe, source.name,
                cwd=source.parent)
    verified_artifact(built.stdout, exe, TARGET, True)
    return built.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    os.environ.update(QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1", LC_ALL="C", DEBUGINFOD_URLS="")
    runner = direct_runner(TARGET, ROOT)
    gdb = shutil.which("gdb") if runner == () else None
    with tempfile.TemporaryDirectory(prefix="qq_elf_call_lines_") as tmp:
        source = Path(tmp).resolve() / "calls.qq"
        source.write_text(SOURCE)
        for flags in (("--profile",), ("--profile", "--strip-traps"), ("--release", "-g", "--strip-traps")):
            exe = source.with_suffix(".elf")
            build(args.qq.resolve(), source, exe, flags)
            pcs = check_calls(exe)
            check_cleanups(exe)
            if runner is not None:
                output = run(*runner, exe)
                require((output.stdout, output.stderr) == (RESULT, ""), output)
            if gdb and flags == ("--profile", "--strip-traps"):
                check_breakpoints(exe, pcs, gdb)
    print("PASS x86-64 optimized ELF call lines" + (" and GDB callers" if gdb else ""))


if __name__ == "__main__":
    main()
