#!/usr/bin/env python3
"""Check ELF and unwind ranges of reachable x86-64 Linux print thunks."""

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
TARGET = "x86_64-linux"
PRINTS = {"u": ("print_u(19)", b"19\n"), "i": ("print_i(-17)", b"-17\n")}
NAME = "__qq_rt$print_"
SECTION = r"\s+PROGBITS\s+([\da-f]+)\s+([\da-f]+)\s+([\da-f]+)\b"
TEXT = re.compile(r"(?m)^\s*\[\s*(\d+)\]\s+\.text" + SECTION)
FDE = re.compile(r"(?m)^([\da-f]+)\s+[\da-f]+\s+[\da-f]+ FDE .*pc=([\da-f]+)\.\.([\da-f]+)\n")
SUBPROGRAM = re.compile(r"(?m)^\s*<1><[\da-f]+>:\s+Abbrev Number: \d+ \(DW_TAG_subprogram\)$")
ATTRIBUTE = re.compile(r"(?m)^\s*<[\da-f]+>\s+(DW_AT_\w+)\s*:\s*(\S+)")


def require(condition, details):
    if not condition:
        raise ValueError(details)


def checked(*args):
    return run(args, capture_output=True, check=True, timeout=45).stdout


def symbols(exe, expected, sections):
    text = TEXT.search(sections)
    require(text is not None, sections)
    section, addr, offset, size = text.groups()
    base, start, length = (int(x, 16) for x in (addr, offset, size))
    code = exe.read_bytes()[start:start + length]
    found = {}
    starts = []
    for line in checked("readelf", "-Ws", exe).decode().splitlines():
        row = line.split()
        if len(row) != 8 or row[3] != "FUNC":
            continue
        pc = int(row[1], 16)
        starts.append(pc)
        if not row[-1].startswith(NAME):
            continue
        label = row[-1].removeprefix(NAME)
        size = int(row[2])
        lo, hi = pc - base, pc - base + size
        require(label not in found and row[3:7] == ["FUNC", "GLOBAL", "DEFAULT", section], line)
        require(0 <= lo <= hi - 6 < hi <= length, line)
        require(code[lo:lo + 4] == b"\x55\x48\x89\xe5" and code[hi - 2:hi] == b"\x5d\xc3", line)
        found[label] = (pc, pc + size)
    require(set(found) == set(expected), (exe.name, "print function symbols", sorted(found), expected))
    require(starts == sorted(set(starts)), (exe.name, "symbol order", starts))
    if len(found) == 2:
        require(found["u"][1] <= found["i"][0], found)
    return found


def frames(exe, sections, expected):
    table = checked("readelf", "--debug-dump=frames-interp", exe).decode()
    entries = list(FDE.finditer(table))
    starts = [int(m[2], 16) for m in entries]
    require(starts == sorted(set(starts)), (exe.name, starts))
    for start, end in expected.values():
        matches = [m for m in entries if (int(m[2], 16), int(m[3], 16)) == (start, end)]
        require(len(matches) == 1, (exe.name, "print unwind extent", hex(start), hex(end)))
        rows = table[matches[0].end():].split("\n\n", 1)[0].splitlines()
        require(rows and rows[0].split() == ["LOC", "CFA", "rbp", "ra"], rows)
        actual = [(int(row[0], 16), *row[1:]) for line in rows[1:] if (row := line.split())]
        wanted = [(start, "rsp+8", "u", "c-8"), (start + 1, "rsp+16", "c-16", "c-8"),
                  (start + 4, "rbp+16", "c-16", "c-8"), (end - 1, "rsp+8", "u", "c-8")]
        require(actual == wanted, (exe.name, actual, wanted))
    if not entries:
        require(".eh_frame_hdr" not in sections, sections)
        return
    hdr = re.search(r"\.eh_frame_hdr" + SECTION, sections)
    frame = re.search(r"\.eh_frame" + SECTION, sections)
    require(hdr is not None and frame is not None, sections)
    base, offset, size = (int(x, 16) for x in hdr.groups())
    frame_base = int(frame[1], 16)
    data = exe.read_bytes()[offset:offset + size]
    require(len(data) == size >= 12, (exe.name, size, len(data)))
    encoding, delta, count = struct.unpack_from("<4siI", data)
    require(encoding == b"\x01\x1b\x03\x3b" and base + 4 + delta == frame_base, data[:12])
    require(size == 12 + 8 * count and count == len(entries), (size, count, len(entries)))
    pairs = [(base + pc, base + fde) for pc, fde in struct.iter_unpack("<ii", data[12:])]
    require(pairs == [(int(m[2], 16), frame_base + int(m[1], 16)) for m in entries], (exe.name, pairs))


def dwarf(exe, expected):
    info = checked("readelf", "--debug-dump=info", exe).decode()
    actual = {}
    for block in SUBPROGRAM.split(info)[1:]:
        attrs = dict(ATTRIBUTE.findall(block))
        name = attrs.get("DW_AT_name", "")
        if not name.startswith(NAME):
            continue
        key = name.removeprefix(NAME)
        require(key not in actual and "DW_AT_decl_line" not in attrs and "DW_AT_decl_file" not in attrs, block)
        start = int(attrs["DW_AT_low_pc"], 16)
        actual[key] = (start, start + int(attrs["DW_AT_high_pc"], 16))
    require(actual == expected, (exe.name, "print DWARF ranges", actual, expected))


def check(qq, folder):
    runner = direct_runner(TARGET, ROOT)
    source = folder / "main.qq"
    for selected in ("", "u", "i", "ui"):
        calls = [f" {PRINTS[k][0]}" for k in selected]
        source.write_text(f"main(){' uses io' if calls else ''}:\n" + "\n".join(calls or [" _=0"]) + "\n")
        output = b"".join(PRINTS[k][1] for k in selected)
        modes = (("release", ("--release",)), ("checked", ("-g",)), ("optimized", ("--release", "-g")),
                 ("profile", ("--profile",)), ("profile-stripped", ("--profile", "--strip-traps")))
        for mode, flags in modes:
            exe = folder / f"{selected or 'none'}-{mode}"
            receipt = checked(qq, "build", "-t", TARGET, *flags, "--verify-output", "--receipt", "-", "-o", exe, source)
            verified_artifact(receipt, exe, TARGET, mode != "checked")
            sections = checked("readelf", "-WS", exe).decode()
            locations = symbols(exe, "" if mode == "release" else selected, sections)
            frames(exe, sections, locations)
            dwarf(exe, locations)
            if runner is not None:
                require(checked(*runner, exe) == output, (exe.name, output))
    print(f"PASS x86-64 Linux print symbols and unwind ({'live' if runner is not None else 'ELF only'})")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not shutil.which("readelf"):
        print("SKIP x86-64 Linux print unwind (readelf unavailable)")
        return
    os.environ.update(QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1", LC_ALL="C")
    with TemporaryDirectory(prefix="qq-output-symbols-") as dirpath:
        check(args.qq.resolve(), Path(dirpath).resolve())


if __name__ == "__main__":
    main()
