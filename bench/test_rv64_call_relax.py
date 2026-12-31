#!/usr/bin/env python3
"""Check RV64 direct call relaxation across branches, aliases and relocations."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from struct import unpack_from
import subprocess
import tempfile

from direct_host import build_verified, direct_runner, require_output
from elf64_text import text_entry_range

ROOT = Path(__file__).resolve().parents[1]
TARGET = "riscv64-linux"
PROGRAM = """
mut initial uint = sum_a(3)
mut callback fn(uint) uint = addressable

sum_a(n uint) uint:
 total = 0
 for i..n: total += i + 4
 total

route(n uint) uint uses state:
 total = 0
 i = 0
 while i < n:
  i++
  if (i & 1) == 0:
   total += forward(i)
   continue
  total += sum_a(i)
 if n == 2:
""" + "  total += sum_b(1)\n" * 300 + """
 total + invoke(callback, n)

sum_b(n uint) uint:
 total = 0
 for i..n: total += i + 4
 total

forward(n uint) uint: sum_a(n) + 1
addressable(n uint) uint: sum_a(n) * 2
invoke(f fn(uint) uint, n uint) uint: f(n)

main() uses io state:
 print_u(route(args_len()) + initial)
 puts("layout")
"""
ASM_PROGRAM = PROGRAM.replace("main() uses io state:", "main() uses io state mmio:\n asm_u32(0x00000013)")


def signed(n: int, bits: int) -> int:
    sign = 1 << (bits - 1)
    return (n ^ sign) - sign


def user_calls(image: bytes) -> tuple[list[int], list[int]]:
    start, entry = text_entry_range(image)
    pairs, short = [], []
    for pos in range(start, entry, 4):
        w, next_w = unpack_from("<II", image, pos)
        if pos + 4 < entry and w & 0xFFF == 0x097 and next_w & 0xFFFFF == 0x080E7:
            delta = signed(w & 0xFFFFF000, 32) + signed(next_w >> 20, 12)
            if start <= pos + delta < entry:
                pairs.append(delta)
        elif w & 0xFFF == 0x0EF:
            imm = ((w >> 31) << 20) | (((w >> 12) & 255) << 12)
            imm |= (((w >> 20) & 1) << 11) | (((w >> 21) & 1023) << 1)
            delta = signed(imm, 21)
            if start <= pos + delta < entry:
                short.append(delta)
    return pairs, short


def run(args: argparse.Namespace, runner: tuple[str, ...], work: Path) -> None:
    source, binary = work / "layout.qq", work / "layout"
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    for mode, flags in (("checked", []), ("release", ["--release", "-O3"])):
        for has_asm, code in ((False, PROGRAM), (True, ASM_PROGRAM)):
            layout = "inline assembly fallback" if has_asm else "nearby calls"
            source.write_text(code)
            build_verified(args.qq.resolve(), TARGET, source, binary, *flags, env=settings)
            for argv, expected in (([], b"27\nlayout\n"), (["extra"], b"1247\nlayout\n")):
                result = subprocess.run([*runner, binary, *argv], capture_output=True, timeout=15)
                require_output(f"{TARGET} {mode} {layout} {argv}", result.returncode,
                               result.stdout, result.stderr, expected)
            pairs, short = user_calls(binary.read_bytes())
            if has_asm:
                if not pairs:
                    raise ValueError("reachable inline assembly should keep wide calls")
            elif pairs:
                raise ValueError(f"found {len(pairs)} wide calls between nearby user functions")
            elif not short or not min(short) < 0 < max(short):
                raise ValueError("expected forward and backward direct JAL calls")
            print(f"PASS {TARGET} {mode} verified output and {layout}")

    # The first and last error handlers used to be more than one JAL apart.
    names = [f"paint{i:05}" for i in range(38_000)]
    names[1] = "ink"  # The last lookup must advance by each name's byte length.
    source.write_text(f"""main() int!{'|'.join(names)} uses io:
 if args_len()==1: return 298
 if args_len()==2: fail {names[0]}
 fail {names[-1]}
""")
    build_verified(args.qq.resolve(), TARGET, source, binary, "--release", env=settings)
    for count, name in enumerate((None, names[0], names[-1])):
        result = subprocess.run([*runner, binary, *(["x"] * count)], capture_output=True, timeout=15)
        expected = (42, b"", b"") if name is None else (1, b"", f"qq error: {name}\n".encode())
        actual = result.returncode, result.stdout, result.stderr
        if actual != expected:
            raise ValueError(f"{TARGET} fallible main expected {expected}, got {actual}")
    print(f"PASS {TARGET} verified fallible main with {len(names)} errors")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        if args.require_emu:
            parser.error("RV64 execution is required")
        print(f"SKIP {TARGET} runner is unavailable")
        return 0
    with tempfile.TemporaryDirectory(prefix="qq_rv64_relax_") as temp:
        run(args, runner, Path(temp))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
