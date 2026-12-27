#!/usr/bin/env python3
"""Verify mixed x86-64 parameter homes and overflow arguments."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import subprocess
from tempfile import TemporaryDirectory

from direct_host import direct_runner
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "bench/fixtures/x64_mixed_params.qq"
LINUX = "x86_64-linux"
WINDOWS = "x86_64-windows"
EXPECTED = (
    b"202\n12615\n-10248635423\n-635202533\n"
    b"101000203\n311000503\n166612\n6575245\n155977\n7005424\n336699\n11110\n13019\n"
)
FRAME_OPERAND = re.compile(r"\[rbp([+-])(0x[0-9a-f]+|[0-9]+)\]")
INSTRUCTION = re.compile(r"^\s*[0-9a-f]+:\s+([a-z0-9]+)\s+(.*)$")


def frame_disp(operand):
    match = FRAME_OPERAND.search(operand)
    if match:
        sign, offset = match.groups()
        return int(sign + offset, 0)
    return None


def check_overflow_load(dis, name):
    body = re.search(rf"^[0-9a-f]+ <{re.escape(name)}>:\n((?:[ \t]+[^\n]+\n)+)", dis, re.MULTILINE)
    assert body, f"missing {name} symbol"
    code = []
    for line in body[1].splitlines():
        match = INSTRUCTION.fullmatch(line)
        if match:
            op, operands = match.groups()
            dst, _, src = "".join(operands.split()).partition(",")
            code.append((op, dst, src))
    for (op, dst, src), (next_op, next_dst, next_src) in zip(code, code[1:]):
        if frame_disp(src) != 16:
            continue
        # Both functions place an i8 in the first overflow slot. A qword home
        # at this point only saves a raw argument for later unpacking.
        if op == next_op == "mov" and dst == next_src and next_dst.startswith("qwordptr[rbp-"):
            raise AssertionError(f"{name} stages the first overflow argument in a temporary qword")
        return
    raise AssertionError(f"{name} does not read the first overflow argument")


def check_shape(objdump, exe):
    syntax = "--x86-asm-syntax=intel" if "llvm" in Path(objdump).name else "-Mintel"
    dis = subprocess.check_output([objdump, "-d", syntax, "--no-show-raw-insn", exe], text=True).lower()
    for name in ("mixed", "counter.report_wide"):
        check_overflow_load(dis, name)


def check_run(runner, exe, target, release):
    good = subprocess.run([*runner, exe], capture_output=True, timeout=20)
    assert (good.returncode, good.stdout, good.stderr) == (0, EXPECTED, b""), good
    bad = subprocess.run([*runner, exe, "bounds"], capture_output=True, timeout=20)
    trap = b"qq trap 0x05\n"
    if target == LINUX and release:
        site, = (i for i, row in enumerate(SOURCE.read_bytes().splitlines(), 1) if b"text[i]" in row)
        trap = f"qq trap 0x05 (bounds) at {SOURCE.name}:{site}\n".encode()
    assert (bad.returncode, bad.stdout, bad.stderr) == (1, b"", trap), bad


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--objdump", default=_objdump_cmd())
    parser.add_argument("--wine", type=Path, help="optional Win64 runner on Linux")
    args = parser.parse_args()
    compiler = args.qq.resolve()
    native_windows = platform.system() == "Windows" and platform.machine().lower() in ("amd64", "x86_64")
    win_runner = () if native_windows else (args.wine.resolve(),) if args.wine else None
    linux_runner = direct_runner(LINUX, ROOT)
    os.environ.setdefault("QQ_STD", str(ROOT / "std"))
    with TemporaryDirectory(prefix="qq-x64-mixed-params-") as directory:
        work = Path(directory)
        for target, runner in ((LINUX, linux_runner), (WINDOWS, win_runner)):
            for release in (False, True):
                exe = work / ("mixed" if target == LINUX else "mixed.exe")
                receipt = work / "receipt.json"
                opts = ["--release"] if release else []
                subprocess.run([compiler, "build", *opts, "-t", target, "--verify-output", "--receipt",
                                receipt, "-o", exe, SOURCE], check=True, timeout=30)
                data = json.loads(receipt.read_text())
                assert (data["target"], data["release"], data["backend_verified"],
                        data["artifact_sha256"]) == (target, release, True, sha256(exe.read_bytes()).hexdigest()), data
                assert data["bounds_retained"] > 0, data
                if runner is not None:
                    check_run(runner, exe, target, release)
        exe = work / "mixed-debug"
        subprocess.run([compiler, "build", "-g", "-O3", "-t", LINUX, "--verify-output",
                        "-o", exe, SOURCE], check=True, timeout=30)
        check_shape(args.objdump, exe)
    print("PASS x86-64 mixed parameter homes and overflow bounds")


if __name__ == "__main__":
    main()
