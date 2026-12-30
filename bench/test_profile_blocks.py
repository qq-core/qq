#!/usr/bin/env python3
"""Check direct x64 runtime ranges, alternate returns and saved caller registers."""

import argparse
import os
from pathlib import Path
import re
import tempfile

from direct_host import verified_artifact
from qq_profile.report import RUNTIME
from test_arg_runtime_unwind import SYMBOL_MODES, X64
from test_elf_call_lines import ROOT, instructions, run
from validate_bins import _objdump_cmd

BLOCK = "__qq_rt_sha256_block"
CRC = [f"__qq_rt_crc32_{suffix}" for suffix in ("8", "32", "64", "str")]
ALL = [BLOCK, *CRC]
SOURCE = """import std/bytes
import std/crypto

sample(s str) uint:
 c=crc32_u8(0,s[0])
 c=crc32_u32(c,s.len as u32)
 c=crc32_u64(c,s.len)
 d=crypto.sha256_bytes(s)
 (c as uint)+(bytes.crc32(s) as uint)+(d[0] as uint)
"""
MAIN = """
main() uses io:
 print_u(sample(arg(1)))
 print_u(__qq_rt_sha256_block(3))

__qq_rt_sha256_block(n uint) uint: n+13
"""


def ranges(exe, names, alias):
    funcs = [line.split() for line in run("readelf", "-Ws", exe).stdout.splitlines() if " FUNC " in line]
    found = sorted((int(r[1], 16), int(r[2]), r[-1]) for r in funcs if r[-1] in names)
    if not RUNTIME.issuperset(names) or sum(r[-1].startswith(alias + "$") for r in funcs) != 1:
        raise AssertionError((names, alias))
    table = run("readelf", "--debug-dump=frames-interp", exe).stdout
    code = run(_objdump_cmd(), "-d", "--no-show-raw-insn", exe).stdout
    targets = {int(pc, 16) for pc in re.findall(r"\b(?:call|jmp)q?[ \t]+((?:0x)?[0-9a-f]+)\b", code)}
    for start, size, name in found:
        end = start + size
        body = [row for row in instructions(exe, name) if start <= row[0] < end]
        if not size or start not in targets or not body or body[0][0] != start:
            raise AssertionError((name, start, size))
        if body[-1][0] != end - 1 or body[-1][1] not in ("ret", "retq"):
            raise AssertionError((name, body[-1]))
        fde, = (s for s in table.split("\n\n") if f"pc={start:016x}..{end:016x}" in s)
        yield name, start, end, fde, body


def check(exe, wanted):
    blocks = list(ranges(exe, ALL, BLOCK))
    if [r[0] for r in blocks] != wanted:
        raise AssertionError((exe, [r[:3] for r in blocks], wanted))
    previous = None
    for name, start, end, fde, body in blocks:
        if previous is not None and start != previous:
            raise AssertionError((name, start, previous))
        previous = end
        check_rows(name, fde, body)


def check_rows(name, fde, body):
    rows = [s.split() for s in fde.splitlines() if re.match(r"^[0-9a-f]{16}\s", s)]
    if name not in (BLOCK, CRC[-1]):
        if rows:
            raise AssertionError(fde)
        return
    # Follow the machine instructions. The dispatch path and the fallback
    # each restore the caller, even where the fallback reuses RBP.
    registers = next(s.split()[2:] for s in fde.splitlines() if "CFA" in s)
    saved = {"ra": "c-8"}
    depth = 8
    states = []
    returns = 0
    for pc, op, arg in body:
        if not states or states[-1][1:] != (depth, saved):
            states.append((pc, depth, saved.copy()))
        op, arg = op.removesuffix("q"), arg.strip()
        if op == "push":
            depth += 8
            saved[arg.lstrip("%")] = f"c-{depth}"
        elif op == "pop":
            del saved[arg.lstrip("%")]
            depth -= 8
        elif op in ("add", "sub") and "%rsp" in arg:
            n = int(arg.split(",")[0].lstrip("$"), 0)
            depth += n if op == "sub" else -n
        elif op == "ret":
            returns += 1
            if depth != 8 or len(saved) != 1:
                raise AssertionError((name, pc, depth, saved))
    if name == BLOCK and (returns < 2 or not any("rbp" in regs for _, _, regs in states)):
        raise AssertionError(name)
    expected = [[f"{pc:016x}", f"rsp+{n}", *(regs.get(reg, "u") for reg in registers)]
                for pc, n, regs in states]
    if rows != expected or any(set(regs) - set(registers) for _, _, regs in states):
        raise AssertionError((name, expected, rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    os.environ.update(QQ_STD=str(ROOT / "std"), LC_ALL="C")
    sparse = "sample(s str) uint: crc32_u32(0,s.len as u32) as uint\n"
    with tempfile.TemporaryDirectory(prefix="qq_block_frames_") as temp:
        root = Path(temp)
        src, exe, meta = root / "blocks.qq", root / "blocks", root / "build.json"
        for source, wanted in ((SOURCE, ALL), (sparse, [CRC[1]])):
            src.write_text(source + MAIN, encoding="ascii")
            for flags in SYMBOL_MODES:
                run(args.qq.resolve(), "build", "-t", X64, *flags, "--verify-output", "--receipt", meta,
                    "-o", exe, src.name, cwd=root)
                verified_artifact(meta.read_bytes(), exe, X64, True)
                check(exe, wanted)
    print("PASS x64 block symbols, caller saves and sparse runtime selection")


if __name__ == "__main__":
    main()
