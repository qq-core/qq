#!/usr/bin/env python3
"""Check shared release trap line text on the three direct ELF targets."""

import argparse
from collections import Counter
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


def direct_line_records(ro, header, prefix):
    after_header = (header + 4 + len(prefix) + 3) & ~3
    key = struct.pack("<I", header)
    ref = struct.pack("<I", header | 1)
    for off in range(after_header, len(ro) - 4, 4):
        shared = ro.startswith(ref, off)
        if not shared and not ro.startswith(key, off):
            continue
        field = off + 4
        if shared:
            if field + 4 > len(ro):
                continue
            delta = struct.unpack_from("<I", ro, field)[0]
            if not 0 < delta <= off or delta % 4:
                continue
            field -= delta
            if ro[field - 4] & 1:
                continue
        length = ro[field]
        line = ro[field + 1:field + 1 + length]
        if len(line) == length and line.endswith(b"\n") and line[:-1].isdigit():
            yield line, shared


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
        counts = Counter()
        if runner is not None:
            ok = run(*runner, exe)
            require((ok.stdout, ok.stderr) == (b"111\n", b""), (target, flags, ok))
        for i, (name, line) in enumerate(sites, 1):
            prefix = f"qq trap 0x05 (bounds) at {name}.qq:".encode()
            suffix = f"{line}\n".encode()
            if stripped:
                require(prefix not in ro, (target, "stripped header", prefix))
            else:
                header = ro.find(prefix) - 4
                require(header >= 0 and ro.count(prefix) == 1, (target, "trap header", prefix))
                records = [shared for text, shared in direct_line_records(ro, header, prefix) if text == suffix]
                require(len(records) == 1, (target, prefix, suffix, records))
                counts[line] += records[0]
            if runner is not None:
                failure = run(*runner, exe, *(["x"] * i), check=False)
                expected = b"qq trap 0x05\n" if stripped else prefix + suffix
                require((failure.returncode, failure.stdout, failure.stderr) == (1, b"", expected), (target, failure))
        if not stripped:
            expected = {99: 0, 100: len(sites) - 5 if sharing else 0, 65536: int(sharing)}
            require(counts == expected, (target, "shared line counts", dict(counts), expected))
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
