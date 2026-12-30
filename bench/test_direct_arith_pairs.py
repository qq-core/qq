#!/usr/bin/env python3
"""Check signed and unsigned arithmetic pairs, trap order and verifier receipts."""

import argparse
from itertools import zip_longest
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from direct_host import direct_runner, matches_target
from direct_linux import TARGETS
from validate_bins import _objdump_cmd
from verify_receipts import build_probe, build_receipt


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "bench/fixtures/direct_arith_pairs.qq"
MASK = (1 << 64) - 1
SIGN = 1 << 63
SEEDS = (0, 1, 2, 101, (1 << 32) - 1, 1 << 32, SIGN, MASK)
SIGNED_SEEDS = (-SIGN, -101, -3, -1, 0, 1, 3, SIGN - 1)
TRAPS = (
    ("zero", "quot_rem", "quot_rem("),
    ("named-zero", "named_pair", "second="),
    ("signed-zero", "signed_quot_rem", "signed_quot_rem("),
    ("signed-rem-zero", "signed_rem_quot", "signed_rem_quot("),
)


def signed_pair(a, b):
    if a == -SIGN and b == -1:
        return -SIGN, 0
    q = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        q = -q
    return q, a - q * b


def expected_output() -> str:
    rows = []
    for a, sa in zip(SEEDS, SIGNED_SEEDS, strict=True):
        for b0, sb in zip(SEEDS, SIGNED_SEEDS, strict=True):
            b = b0 or 1
            q, r = divmod(a, b)
            h, l = divmod(a * b, 1 << 64)
            sq, sr = divmod((a + 1) & MASK, b)
            eq = ((a + 1) & MASK) // b
            er = ((a + 2) & MASK) % b
            c = 1 if b == 2 else b
            fields = (q, r, r, q, h, l, l, h, q, r, sq, sr, eq, er, a // c, a % (c ^ 2), ((q ^ b) + r) & MASK)
            rows.append(":".join(map(str, fields)))
            q, r = signed_pair(sa, sb or 1)
            rows.append(f"{q}:{r}:{r}:{q}")
    return "\n".join(rows) + "\n"


def run(command):
    return subprocess.run(command, cwd=ROOT, capture_output=True, timeout=60)


def output(command):
    result = run(command)
    if result.returncode:
        raise ValueError(f"{command!r} exited {result.returncode}: {result.stdout!r} {result.stderr!r}")
    return result.stdout.decode()


def check_output(command, expected, lane):
    result = run(command)
    if result.returncode or result.stderr:
        raise ValueError(f"{lane} exited {result.returncode} with stderr {result.stderr!r}")
    found = result.stdout.splitlines(keepends=True)
    wanted = expected.encode().splitlines(keepends=True)
    for line, (a, b) in enumerate(zip_longest(found, wanted), 1):
        if a != b:
            raise ValueError(f"{lane} row {line}: expected {b!r}, got {a!r}")


def check_traps(command, lane):
    lines = SOURCE.read_text(encoding="utf-8").splitlines()
    for arg, symbol, prefix in TRAPS:
        line, = (i for i, text in enumerate(lines, 1) if text.lstrip().startswith(prefix))
        caller, = (i for i, text in enumerate(lines, 1) if f"={symbol}(" in text and text.endswith(",0)"))
        expected = (f"qq trap 0x10 (div0)\n  in {symbol} ({SOURCE.name}:{line})\n"
                    f"  in main ({SOURCE.name}:{caller})\n").encode()
        trap = run([*command, arg])
        if (trap.returncode, trap.stdout, trap.stderr) != (1, b"", expected):
            raise ValueError(f"{lane} {arg}: expected {expected!r}, got {trap!r}")


def check_shape(target, binary):
    div_counts = {"quot_rem": 1, "rem_quot": 1, "named_pair": 1, "stack_pair": 1, "unpacked": 1,
                  "effect_pair": 2, "other_divisor": 2}
    if target == "x86_64-linux":
        tool = _objdump_cmd()
        operations = {"divq?": div_counts, "i?mulq?": {"wide_hi_lo": 1, "wide_lo_hi": 1}}
    elif target == "aarch64-linux":
        tool = shutil.which("aarch64-linux-gnu-objdump") or _objdump_cmd()
        operations = {"udiv": div_counts, "msub": dict.fromkeys(div_counts, 1)}
    else:
        return
    select = "--disassemble-symbols" if Path(tool).name.startswith("llvm-objdump") else "--disassemble"
    for operation, counts in operations.items():
        for symbol, count in counts.items():
            asm = output([tool, "-d", f"{select}={symbol}", binary])
            if f"<{symbol}>:" not in asm or len(re.findall(rf"\b{operation}\s", asm)) != count:
                raise ValueError(f"{target} {symbol}: expected {count} occurrences of {operation}\n{asm}")


def checked_image(qq, probe, target, release, binary, lane):
    proof = build_receipt(qq, probe, target, SOURCE, binary, os.environ, release=release, debug=True, cwd=ROOT)
    if proof["release"] is not release:
        raise ValueError(f"{lane}: receipt has the wrong build profile")
    plain = binary.with_name(binary.name + "-ordinary")
    flags = ("--release",) if release else ()
    output([qq, "build", *flags, "--debug", "-t", target, "-o", plain, SOURCE])
    data = binary.read_bytes()
    if not matches_target(data, target):
        raise ValueError(f"{lane}: wrong artifact format or CPU")
    if data != plain.read_bytes():
        raise ValueError(f"{lane}: ordinary and verified images differ")


def check_target(qq, target, work, probe, expected):
    runner = direct_runner(target, ROOT)
    if runner is None:
        raise ValueError(f"no runner for {target}")
    for release in (False, True):
        mode = "release" if release else "dev"
        lane = f"{target} {mode}"
        binary = work / f"{target}-{mode}"
        checked_image(qq, probe, target, release, binary, lane)
        command = [*runner, binary]
        check_output(command, expected, lane)
        check_traps(command, lane)
        if release:
            check_shape(target, binary)
        print(f"PASS {lane} arithmetic pairs, four trap sites and verifier receipt replay")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--target", choices=TARGETS, action="append")
    args = parser.parse_args()
    qq = args.qq.resolve()
    os.environ["QQ_STD"] = str(ROOT / "std")
    os.environ["QQ_NO_CACHE"] = "1"
    expected = expected_output()
    for compiler in (qq, args.stage0.resolve()):
        check_output([compiler, "run", "-t", "interp", SOURCE], expected, str(compiler))
    with tempfile.TemporaryDirectory(prefix="qq_arith_pairs_") as name:
        work = Path(name)
        probe = build_probe(qq, ROOT, work, os.environ, direct=direct_runner("x86_64-linux", ROOT) == ())
        for target in args.target or TARGETS:
            check_target(qq, target, work, probe, expected)


if __name__ == "__main__":
    main()
