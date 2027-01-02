#!/usr/bin/env python3
"""Check shared release trap line text on the three direct ELF targets."""

import argparse
import os
from pathlib import Path
import struct
import tempfile

from direct_host import direct_runner, verified_artifact
from test_release_traps import ROOT, TARGETS, direct_rodata, run

SITES = tuple(zip("abcdef", (99, 99, 100, 100, 65536, 65536), strict=True))


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def trap_prefix(name):
    return f"qq trap 0x05 (bounds) at {name}.qq:".encode()


def aligned(ro, end):
    offset = (end + 3) & ~3
    require(offset <= len(ro) and not any(ro[end:offset]), ("invalid line table padding", end))
    return offset


def check_line_table(ro, sites, sharing):
    # These fixtures end .rodata with one bounds check per file, in backend order.
    pending = {trap_prefix(name): (name, line) for name, line in sites}
    cursor = ro.find(b"qq trap ") - 4
    require(cursor >= 0 and cursor % 4 == 0, ("missing or unaligned line table", cursor))
    inline = {}
    shared = set()
    while pending:
        header = aligned(ro, cursor)
        require(header + 4 <= len(ro), ("missing trap header", header))
        size = struct.unpack_from("<I", ro, header)[0]
        end = header + 4 + size
        prefix = ro[header + 4:end]
        require(prefix in pending, ("unexpected trap header", header, size))
        name, line = pending.pop(prefix)
        record = aligned(ro, end)
        # Only a previous inline record for this exact line can supply its text.
        if sharing and line >= 100 and line in inline:
            row = struct.pack("<II", header | 1, record - inline[line])
            shared.add(name)
        else:
            suffix = f"{line}\n".encode()
            row = struct.pack("<IB", header, len(suffix)) + suffix
            inline[line] = record
        require(ro.startswith(row, record), ("invalid line record", prefix, line, record))
        cursor = record + len(row)
    require(cursor == len(ro), ("trailing line data", cursor, len(ro)))
    return shared


def fixture(folder, sites):
    folder.mkdir()
    source = folder / "main.qq"
    imports = [f"import {name}" for name, _ in sites]
    body = ["main() uses io:", " n=args_len()", ' if n==1: print_u(a.read("ok",0))']
    for i, (name, line) in enumerate(sites, 2):
        (folder / f"{name}.qq").write_text("\n" * (line - 2) + "read(s str,i uint) uint:\n s[i] as uint\n")
        body.append(f' elif n=={i}: print_u({name}.read("ok",n))')
    source.write_text("\n".join([*imports, *body, ""]))
    return source


def check(qq, source, target, sites, sharing):
    runner = direct_runner(target, ROOT)
    exe = source.with_name(target)
    for stripped in (False, True):
        flags = ("--strip-traps",) if stripped else ()
        built = run(qq, "build", "-t", target, "--release", *flags, "--verify-output",
                    "--receipt", "-", "-o", exe, source)
        verified_artifact(built.stdout, exe, target, True)
        ro = direct_rodata(exe.read_bytes())
        if not stripped:
            check_line_table(ro, sites, sharing)
        if runner is not None:
            ok = run(*runner, exe)
            require((ok.stdout, ok.stderr) == (b"111\n", b""), (target, flags, ok))
        for i, (name, line) in enumerate(sites, 1):
            prefix = trap_prefix(name)
            if stripped:
                require(prefix not in ro, (target, "stripped header", prefix))
            if runner is not None:
                failure = run(*runner, exe, *(["x"] * i), check=False)
                expected = b"qq trap 0x05\n" if stripped else prefix + f"{line}\n".encode()
                require((failure.returncode, failure.stdout, failure.stderr) == (1, b"", expected), (target, failure))
    mode = "live" if runner is not None else "ELF only"
    layout = "shared" if sharing else "inline"
    print(f"PASS {target} {layout} line records and stripping ({mode})")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    os.environ.update(QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1", LC_ALL="C")
    with tempfile.TemporaryDirectory(prefix="qq_direct_trap_lines_") as directory:
        # Fifteen repeats save 60 padded bytes. Sixteen meet the 64-byte budget.
        for number in (13, 14):
            sites = SITES + tuple((f"extra{i}", 100) for i in range(number))
            source = fixture(Path(directory).resolve() / str(number), sites)
            for target in TARGETS:
                check(args.qq.resolve(), source, target, sites, sharing=number == 14)


if __name__ == "__main__":
    main()
