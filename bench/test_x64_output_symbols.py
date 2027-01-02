#!/usr/bin/env python3
"""Check ELF and unwind ranges of x86-64 Linux print helpers and callbacks."""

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
CALLBACK = "__qq_callback$"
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


def symbols(exe, expected, callback, sections):
    text = TEXT.search(sections)
    require(text is not None, sections)
    section, addr, offset, size = text.groups()
    base, start, length = (int(x, 16) for x in (addr, offset, size))
    code = exe.read_bytes()[start:start + length]
    found = {}
    previous = base
    for line in checked("readelf", "-Ws", exe).decode().splitlines():
        row = line.split(maxsplit=7)
        if len(row) != 8 or row[3] != "FUNC" or row[6] == "UND":
            continue
        pc = int(row[1], 16)
        size = int(row[2])
        name = row[-1]
        require(previous <= pc < pc + size <= base + length, (exe.name, line))
        previous = pc + size
        if not name.startswith((NAME, CALLBACK)):
            continue
        lo, hi = pc - base, pc - base + size
        require(name not in found and row[3:7] == ["FUNC", "GLOBAL", "DEFAULT", section], line)
        is_callback = name.startswith(CALLBACK)
        if is_callback:
            require(name == f"{CALLBACK}{lo}", line)
        epilogue = b"\xc9\xc3" if is_callback else b"\x5d\xc3"
        require(size >= 6 and code[lo:lo + 4] == b"\x55\x48\x89\xe5" and code[hi - 2:hi] == epilogue, line)
        found[name] = (pc, pc + size)
    prints = {s for s in found if s.startswith(NAME)}
    require(prints == {NAME + k for k in expected}, (exe.name, "print symbols", found, expected))
    require(len(found) - len(prints) == int(callback), (exe.name, "callback symbols", found))
    return found


def frames(exe, sections, expected):
    table = checked("readelf", "--debug-dump=frames-interp", exe).decode()
    entries = list(FDE.finditer(table))
    starts = [int(m[2], 16) for m in entries]
    require(starts == sorted(set(starts)), (exe.name, starts))
    for start, end in expected.values():
        matches = [m for m in entries if (int(m[2], 16), int(m[3], 16)) == (start, end)]
        require(len(matches) == 1, (exe.name, "helper unwind extent", hex(start), hex(end)))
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
        if not name.startswith((NAME, CALLBACK)):
            continue
        require(name not in actual and "DW_AT_decl_line" not in attrs and "DW_AT_decl_file" not in attrs, block)
        start = int(attrs["DW_AT_low_pc"], 16)
        actual[name] = (start, start + int(attrs["DW_AT_high_pc"], 16))
    require(actual == expected, (exe.name, "helper DWARF ranges", actual, expected))


def check(qq, folder):
    runner = direct_runner(TARGET, ROOT)
    source = folder / "main.qq"
    # The same function pointer needs a C adapter only with a reachable extern call.
    cases = (("", ""), ("u", ""), ("i", ""), ("ui", ""), ("", "local"), ("", "callback"), ("ui", "callback"))
    for selected, kind in cases:
        callback = kind == "callback"
        prefix = "extern abs(n i32) i32\n" if kind or selected == "i" else ""
        calls = [f" {PRINTS[k][0]}" for k in selected]
        effects = " io" if selected else ""
        if kind:
            prefix += "small(x f32,y i8) f32: x+(y as f32)\n"
            calls[:0] = [" cb=small", " if cb(4.5,-6)!=-1.5: return 1"]
        if callback:
            effects += " mem"
            calls.insert(0, " if abs(-7)!=7: return 2")
        prefix += "main() int" + (f" uses{effects}" if effects else "") + ":\n"
        source.write_text(prefix + "\n".join([*calls, " 0"]) + "\n")
        output = b"".join(PRINTS[k][1] for k in selected)
        modes = (("release", ("--release",)), ("checked", ("-g",)), ("optimized", ("--release", "-g")),
                 ("profile", ("--profile",)), ("profile-stripped", ("--profile", "--strip-traps")))
        for mode, flags in modes:
            exe = folder / "-".join(filter(None, (selected or "none", kind, mode)))
            receipt = checked(qq, "build", "-t", TARGET, *flags, "--verify-output", "--receipt", "-", "-o", exe, source)
            verified_artifact(receipt, exe, TARGET, mode != "checked")
            sections = checked("readelf", "-WS", exe).decode()
            debug = mode != "release"
            locations = symbols(exe, selected if debug else "", callback and debug, sections)
            frames(exe, sections, locations)
            dwarf(exe, locations)
            if runner is not None:
                require(checked(*runner, exe) == output, (exe.name, output))
    print(f"PASS x86-64 Linux print and callback symbols and unwind ({'live' if runner is not None else 'ELF only'})")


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
