#!/usr/bin/env python3
"""Check AArch64 ELF unwind state inside emitted integer print thunks."""

import argparse
import os
from pathlib import Path
import re
import shutil
import struct
from subprocess import run
from tempfile import TemporaryDirectory

from direct_host import direct_runner, verified_artifact

ROOT = Path(__file__).resolve().parents[1]
TARGET = "aarch64-linux"
PRINTS = {"u": ("print_u(19)", b"19\n"), "i": ("print_i(-17)", b"-17\n")}
PREFIX = "__qq_rt$print_"
TEXT = re.compile(r"(?m)^\s*\[\s*(\d+)\]\s+\.text\s+PROGBITS\s+([\da-f]+)\s+([\da-f]+)\s+([\da-f]+)\b")
FDE = re.compile(r"(?m)^([\da-f]+)\s+[\da-f]+\s+[\da-f]+ FDE .*pc=([\da-f]+)\.\.([\da-f]+)\n")


def require(condition, context):
    if not condition:
        raise ValueError(context)


def checked(*args):
    return run(args, capture_output=True, check=True, timeout=45).stdout


def symbols(exe, expected, text):
    section, address, offset, span = text.groups()
    base, start, size = (int(x, 16) for x in (address, offset, span))
    code = exe.read_bytes()[start:start + size]
    locations = {}
    funcs = []
    for lines in checked("readelf", "-Ws", exe).decode().splitlines():
        row = lines.split()
        if len(row) != 8 or row[3] != "FUNC" or row[6] != section:
            continue
        pc, length = int(row[1], 16), int(row[2])
        funcs.append((pc, pc + length))
        if not row[-1].startswith(PREFIX):
            continue
        label = row[-1].removeprefix(PREFIX)
        lo, hi = pc - base, pc - base + length
        require(label not in locations and row[3:7] == ["FUNC", "GLOBAL", "DEFAULT", section], row)
        require(0 <= lo <= hi - 12 < hi <= size and lo % 4 == hi % 4 == 0, row)
        # stp x29, x30, [sp, #-48]! and ldp x29, x30, [sp], #48 followed by ret.
        require(code[lo:lo + 4] == b"\xfd\x7b\xbd\xa9" and code[hi - 8:hi] == b"\xfd\x7b\xc3\xa8\xc0\x03\x5f\xd6", row)
        locations[label] = (pc, pc + length)
    require(set(locations) == set(expected), (exe.name, "print function symbols", sorted(locations), expected))
    if len(locations) == 2:
        require(locations["u"][1] <= locations["i"][0], locations)
    require(funcs == sorted(set(funcs)), (exe, "function symbol order", funcs))
    return tuple(locations.values()), funcs


def dwarf_ranges(exe):
    info = checked("readelf", "--debug-dump=info", exe).decode()
    entries = re.split(r"(?m)^\s*<\d+><[0-9a-f]+>: Abbrev Number: \d+ ", info)
    out = []
    for entry in entries:
        if not entry.startswith("(DW_TAG_subprogram)"):
            continue
        name = re.search(r"DW_AT_name\s*:\s*(\S+)\s*$", entry, re.M)
        if name is None or not name[1].startswith(PREFIX):
            continue
        start = re.search(r"DW_AT_low_pc\s*:\s*(0x[\da-f]+)", entry)
        size = re.search(r"DW_AT_high_pc\s*:\s*(0x[\da-f]+)", entry)
        require(start is not None and size is not None, entry)
        require("DW_AT_decl_line" not in entry, (exe, entry))
        lo, length = int(start[1], 16), int(size[1], 16)
        out.append((lo, lo + length))
    return out


def frames(exe, sections, expected, funcs):
    table = checked("readelf", "--debug-dump=frames-interp", exe).decode()
    entries = list(FDE.finditer(table))
    starts = [int(m[2], 16) for m in entries]
    require(starts == sorted(set(starts)), (exe, starts))
    extents = {(int(m[2], 16), int(m[3], 16)) for m in entries}
    require(set(funcs) <= extents, (exe, "missing frame range", set(funcs) - extents))
    require(dwarf_ranges(exe) == list(expected), (exe, "print DWARF extent", expected))
    for start, end in expected:
        matches = [m for m in entries if (int(m[2], 16), int(m[3], 16)) == (start, end)]
        require(len(matches) == 1, (exe, "print unwind extent", hex(start), hex(end)))
        rows = table[matches[0].end():].split("\n\n", 1)[0].splitlines()
        require(rows[0].split() == ["LOC", "CFA", "x29", "ra"], rows)
        expected_rows = ((start, "sp+0", "u", "s"), (start + 4, "sp+48", "c-48", "c-40"),
                         (end - 4, "sp+0", "u", "s"))
        actual = [tuple((int(row[0], 16), *row[1:])) for line in rows[1:] if (row := line.split())]
        require(actual == list(expected_rows), (exe, actual, expected_rows))
    if not entries:
        return
    loc = r"\s+PROGBITS\s+([\da-f]+)\s+([\da-f]+)\s+([\da-f]+)\b"
    hdr = re.search(r"\.eh_frame_hdr" + loc, sections)
    frame = re.search(r"\.eh_frame" + loc, sections)
    require(hdr is not None and frame is not None, sections)
    base, offset, size = (int(i, 16) for i in hdr.groups())
    frame_base = int(frame[1], 16)
    data = exe.read_bytes()[offset:offset + size]
    encoding, delta, count = struct.unpack_from("<4siI", data)
    require(encoding == b"\x01\x1b\x03\x3b" and base + 4 + delta == frame_base, data)
    require(size == 12 + 8 * count and count == len(entries), (size, count, len(entries)))
    pairs = [(base + pc, base + fde) for pc, fde in struct.iter_unpack("<ii", data[12:])]
    require(pairs == [(int(m[2], 16), frame_base + int(m[1], 16)) for m in entries], (exe, pairs))


def check(qq, folder):
    runner = direct_runner(TARGET, ROOT)
    source = folder / "main.qq"
    for selected in ("", "u", "i", "ui"):
        calls = [f" {PRINTS[k][0]}" for k in selected]
        source.write_text(f"main(){' uses io' if calls else ''}:\n" + "\n".join(calls or [" _=0"]) + "\n")
        output = b"".join(PRINTS[k][1] for k in selected)
        cases = (("release", ("--release",)), ("checked", ("-g",)), ("optimized", ("--release", "-g")),
                 ("profile", ("--profile",)), ("profile-stripped", ("--profile", "--strip-traps")))
        for mode, flags in cases:
            exe = folder / f"{selected or 'none'}-{mode}"
            receipt = checked(qq, "build", "-t", TARGET, *flags, "--verify-output", "--receipt", "-", "-o", exe, source)
            verified_artifact(receipt, exe, TARGET, mode != "checked")
            sections = checked("readelf", "-WS", exe).decode()
            text = TEXT.search(sections)
            require(text is not None, sections)
            locations, funcs = symbols(exe, "" if mode == "release" else selected, text)
            frames(exe, sections, locations, funcs)
            if runner is not None:
                require(checked(*runner, exe) == output, (exe.name, output))
    print(f"PASS AArch64 integer print symbols and unwind ({'live' if runner is not None else 'ELF only'})")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not shutil.which("readelf"):
        print("SKIP AArch64 integer print unwind (readelf unavailable)")
        return
    os.environ.update(QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1", LC_ALL="C")
    with TemporaryDirectory(prefix="qq-a64-print-unwind-") as directory:
        check(args.qq.resolve(), Path(directory).resolve())


if __name__ == "__main__":
    main()
