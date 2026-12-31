#!/usr/bin/env python3
"""Check direct Linux block and directory helper ranges and saved registers."""

import argparse
import os
from pathlib import Path
import re
import struct
import tempfile

from direct_host import build_verified, direct_runner, require_output
from qq_profile.report import RUNTIME
from test_a64_print_unwind import TARGET as ARM, TEXT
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


RET = 0xD65F03C0
LIST = "__qq_rt_read_dir"
COPY = "__qq_rt_fs_component"
AT = "__qq_rt_fs_at"
NAMES = [LIST, COPY, AT]
OPEN = """import std/fs

main() int uses io alloc:
 use root=fs.open_dir(".") !_: return 1
 use dir=root.open_dir("child") !_: return 2
"""
ENUMERATE = """ use files=fs.list_dir("child") !_: return 3
 print_u(files.len())
"""
END = """ print_u(__qq_rt_fs_at(4))
 0

__qq_rt_fs_at(n uint) uint: n+7
"""


def symbols(exe, names, alias):
    funcs = [line.split() for line in run("readelf", "-Ws", exe).stdout.splitlines() if " FUNC " in line]
    if sum(r[-1].startswith(alias + "$") for r in funcs) != 1:
        raise AssertionError(alias)
    return [(int(r[1], 16), int(r[2]), r[-1]) for r in funcs if r[-1] in names]


def frame_rows(fde):
    return [line.split() for line in fde.splitlines() if re.match(r"^[0-9a-f]{16}\s", line)]


def x64_ranges(exe, names, alias):
    if not RUNTIME.issuperset(names):
        raise AssertionError(names)
    found = sorted(symbols(exe, names, alias))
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


def block_ranges(exe, wanted):
    blocks = list(x64_ranges(exe, ALL, BLOCK))
    if [r[0] for r in blocks] != wanted:
        raise AssertionError((exe, [r[:3] for r in blocks], wanted))
    previous = None
    for name, start, end, fde, body in blocks:
        if previous is not None and start != previous:
            raise AssertionError((name, start, previous))
        previous = end
        block_frame(name, fde, body)


def block_frame(name, fde, body):
    rows = frame_rows(fde)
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


def directory_frame(name, fde, code):
    rows = frame_rows(fde)
    body = [(pc, op.removesuffix("q"), arg.strip()) for pc, op, arg in code]
    if name == COPY:
        if rows or any(op in ("push", "pop") for _, op, _ in body):
            raise AssertionError(fde)
        return
    registers = next(line.split()[2:] for line in fde.splitlines() if "CFA" in line)
    # The descriptor dispatcher has two framed exits between stackless paths.
    exits = [i + 1 for i, (_, op, arg) in enumerate(body) if (op, arg) == ("pop", "%rbp")]
    if len(exits) != (2 if name == AT else 1) or any(body[i][1] != "ret" for i in exits):
        raise AssertionError((name, exits))
    saved = {"ra": "c-8"}
    active = {}
    cfa = "rsp+8"
    expected = []
    for i, (pc, op, arg) in enumerate(body):
        state = [cfa, *(saved.get(reg, "u") for reg in registers)]
        if set(saved) - set(registers):
            raise AssertionError((name, pc, saved))
        if not expected or expected[-1][1:] != state:
            expected.append([f"{pc:016x}", *state])
        if op == "push":
            saved[arg.lstrip("%")] = f"c-{8 * (len(saved) + 1)}"
            if arg == "%rbp":
                cfa = "rsp+16"
            active = saved.copy()
        elif op == "mov" and arg.replace(" ", "") == "%rsp,%rbp":
            cfa = "rbp+16"
        elif op == "pop":
            del saved[arg.lstrip("%")]
            if arg == "%rbp":
                cfa = "rsp+8"
        elif op == "ret":
            if cfa != "rsp+8" or len(saved) != 1:
                raise AssertionError((name, pc, saved))
            if i in exits[:-1]:
                saved = active.copy()
                cfa = "rbp+16"
    if expected != rows:
        raise AssertionError((name, expected, rows))


def arm_frame(name, start, code, fde):
    rows = frame_rows(fde)
    if name == COPY:
        if rows:
            raise AssertionError(fde)
        return
    regs = [f"x{n}" for n in range(19, 25 if name == LIST else 23)] + ["x29", "ra"]
    if next(r.split()[2:] for r in fde.splitlines() if "CFA" in r) != regs:
        raise AssertionError(fde)

    # Locate the actual register pairs in the instruction stream. Each row
    # takes effect after the instruction, including each alternate exit.
    def locate(*words):
        return [start + 4 * i for i in range(len(code)) if code[i:i + len(words)] == words]

    expected = []

    def row(pc, cfa="sp+0", pair=0, saved=0):
        offsets = [32, 24, 16, 8, 64, 56][:saved]
        tail = [f"c-{pair}", f"c-{pair - 8}"] if pair else ["u", "s"]
        expected.append([f"{pc:016x}", cfa, *(f"c-{n}" for n in offsets), *(["u"] * (len(regs) - 2 - saved)), *tail])

    row(start)
    if name == LIST:
        dot, = locate(0xA9BE7BFD)  # stp x29, x30, [sp, #-32]!
        opened, = locate(0xA8C27BFD)
        row(dot + 4, "sp+32", 32)
        row(opened + 4)
    # Both arms of read_dir save x29..x30, x19..x20, x21..x22 and link x29.
    entries = locate(0xA9BD7BFD, 0xA90153F3, 0xA9025BF5, 0x910003FD)
    if len(entries) != (2 if name == LIST else 1):
        raise AssertionError((name, entries))
    for i, pc in enumerate(entries):
        if i:
            row(pc)
        for n in range(3):
            row(pc + 4 * (n + 1), "sp+48", 48, 2 * n)
        row(pc + 16, "x29+48", 48, 4)
    first, last = locate(0xA9425BF5, 0xA94153F3, 0xA8C37BFD, RET)
    for pc in (first, last):
        row(pc + 4, "x29+48", 48, 2)
        row(pc + 8, "x29+48", 48)
        row(pc + 12)
        if pc == first:
            row(pc + 16, "x29+48", 48, 4)
            if name == LIST:
                push, = locate(0xA9BF63F7)  # stp x23, x24, [sp, #-16]!
                pop, = locate(0xA8C163F7)
                row(push + 4, "x29+48", 48, 6)
                row(pop + 4, "x29+48", 48, 4)
    if name == AT:
        # File locking has two push pairs, 16 scratch bytes and no frame link.
        lock, = locate(0xA9BF7BFD, 0xA9BF53F3, 0xD10043FF)
        row(lock + 4, "sp+16", 16)
        row(lock + 8, "sp+32", 16, 2)
        row(lock + 12, "sp+48", 16, 2)
        ok, bad = locate(0x910043FF, 0xA8C153F3, 0xA8C17BFD, RET)
        for pc in (ok, bad):
            row(pc + 4, "sp+32", 16, 2)
            row(pc + 8, "sp+16", 16)
            row(pc + 12)
            if pc == ok:
                row(pc + 16, "sp+48", 16, 2)
    if rows != expected:
        raise AssertionError((name, expected, rows))


def arm_ranges(exe, listing):
    found = symbols(exe, NAMES, AT)
    wanted = [COPY, AT, LIST] if listing else [COPY, AT]
    if [name for _, _, name in found] != wanted or found[0][0] + found[0][1] != found[1][0]:
        raise AssertionError((wanted, found))
    text = TEXT.search(run("readelf", "-SW", exe).stdout)
    base, offset, size = (int(x, 16) for x in text.groups()[1:])
    words = struct.unpack_from(f"<{size // 4}I", exe.read_bytes(), offset)
    # B and BL have a signed 26-bit displacement in instruction words.
    targets = {base + 4 * (i + (w & 0x1ffffff) - (w & 0x2000000)) for i, w in enumerate(words)
               if w & 0x7c000000 == 0x14000000}
    frames = run("readelf", "--debug-dump=frames-interp", exe).stdout
    for start, length, name in found:
        end = start + length
        body = words[(start - base) // 4:(end - base) // 4]
        if start not in targets or length != 4 * len(body) or not body or body[-1] != RET:
            raise AssertionError((name, start, length))
        fde, = (s for s in frames.split("\n\n") if f"pc={start:016x}..{end:016x}" in s)
        arm_frame(name, start, body, fde)


def images(qq, root, target, name, source):
    src, exe = root / f"{name}.qq", root / name
    src.write_text(source, encoding="ascii")
    for flags in SYMBOL_MODES:
        if not build_verified(qq, target, src.name, exe, *flags, cwd=root)["release"]:
            raise AssertionError(flags)
        yield exe


def check_blocks(qq):
    sparse = "sample(s str) uint: crc32_u32(0,s.len as u32) as uint\n"
    with tempfile.TemporaryDirectory(prefix="qq_block_frames_") as temp:
        root = Path(temp)
        for source, wanted in ((SOURCE, ALL), (sparse, [CRC[1]])):
            for exe in images(qq, root, X64, "blocks", source + MAIN):
                block_ranges(exe, wanted)
    print("PASS x64 block symbols, caller saves and sparse runtime selection")


def check_paths(qq, target):
    runner = direct_runner(target, ROOT)
    with tempfile.TemporaryDirectory(prefix="qq_dir_frames_") as temp:
        root = Path(temp)
        (root / "child").mkdir()
        (root / "child" / "item").touch()
        for listing, wanted in ((ENUMERATE, NAMES), ("", [COPY, AT])):
            for exe in images(qq, root, target, "paths", OPEN + listing + END):
                if target == ARM:
                    arm_ranges(exe, listing)
                else:
                    spans = list(x64_ranges(exe, NAMES, AT))
                    if [s[0] for s in spans] != wanted or spans[-2][2] != spans[-1][1]:
                        raise AssertionError((wanted, [s[:3] for s in spans]))
                    for name, _, _, fde, body in spans:
                        directory_frame(name, fde, body)
                if runner is not None:
                    result = run(*runner, exe, cwd=root)
                    expected = "1\n11\n" if listing else "11\n"
                    require_output(exe, result.returncode, result.stdout, result.stderr, expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    os.environ.update(QQ_STD=str(ROOT / "std"), LC_ALL="C")
    qq = args.qq.resolve()
    check_blocks(qq)
    for target in (X64, ARM):
        check_paths(qq, target)
    print("PASS x64 and AArch64 directory helper ranges, saved registers and alternate exits")


if __name__ == "__main__":
    main()
