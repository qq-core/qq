#!/usr/bin/env python3
"""Look up an optimized macOS recursive caller by its Mach-O function symbol."""
import argparse
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

from qq_profile import sampling

ROOT = Path(__file__).resolve().parents[1]
# Methods on two different types named Row must have distinct profiler symbols.
MODULE = """import std/vec
struct Row: n uint
build(n uint) uint uses alloc:
 use rows=vec.new<Row>()
 rows.push(Row{n})
 rows[0].n
"""
PROBE = """import first
import other
import std/str
import Worker as helper
struct Worker: n uint
Worker.build() uint: n+1
__qq_entry(n uint) uint: n*2
__qq_init(n uint) uint: n*3
mut seed=__qq_init(1)
walk(n uint) uint uses io:
 if n==0: return args_len()
 x=walk(n-1)
 x*2+n
main() uses io alloc state:
 w=Worker{seed}
 search fn(str,byte) ?uint=if seed==1: str.index_of_byte else: str.last_index_of_byte
 print_u(search("aba",'a')??9)
 print_u(walk(first.build(args_len())+other.build(1)))
 print_u(__qq_entry(w.build()+helper.build(seed)))
"""


def symbols(data):
    ncmds, length = struct.unpack_from("<II", data, 16)
    p = 32
    commands = {}
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, p)
        commands[cmd] = p
        if cmd == 0x19 and data[p + 8:p + 15] == b"__TEXT\0":
            text = p + 72
            assert data[text:text + 7] == b"__text\0"
            address, limit, offset = struct.unpack_from("<QQI", data, text + 32)
        p += size
    assert p == 32 + length
    start, count, names, size = struct.unpack_from("<4I", data, commands[2] + 8)
    dynamic = struct.unpack_from("<6I", data, commands[11] + 8)
    local, imported = dynamic[1], dynamic[5]
    assert dynamic == (0, local, local, 0, local, imported) and count == local + imported, dynamic
    indirect, entries = struct.unpack_from("<2I", data, commands[11] + 56)
    after_nlists = start + count * 16
    assert (indirect, entries) == (after_nlists if imported else 0, 2 * imported)
    signature, = struct.unpack_from("<I", data, commands[0x1D] + 8)
    assert after_nlists + entries * 4 == names and names + size <= signature
    found = {}
    for i in range(local):
        idx, kind, section, desc, pc = struct.unpack_from("<IBBHQ", data, start + i * 16)
        assert (kind, section, desc) == (14, 1, 0) and address <= pc < address + limit
        name = data[names + idx:data.index(b"\0", names + idx, names + size)].decode()
        assert name not in found, (name, pc)
        found[name] = offset + pc - address
    return found


def main():
    if not __debug__:
        raise SystemExit("Mach-O profile checks require Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    os.environ["QQ_STD"] = str(ROOT / "std")
    with tempfile.TemporaryDirectory(prefix="qq_macho_profile_") as td:
        cwd = Path(td).resolve()
        src, exe = cwd / "main.qq", cwd / "probe"
        src.write_text(PROBE)
        src.with_name("Worker.qq").write_text("build(n uint) uint: n+2\n")
        for module in ("first.qq", "other.qq"):
            src.with_name(module).write_text(MODULE)
        for flags in (["--release"], ["--profile"], ["--release", "-g"]):
            cmd = [args.qq, "build", "-t", "aarch64", *flags, "--verify-output", "-o", exe, src]
            subprocess.run(cmd, check=True, timeout=30)
            data = exe.read_bytes()
            found = symbols(data)
            if flags == ["--release"]:
                assert not found, found
                continue
            expected = {
                "_std/vec.Vec$first.Row.push": 1, "_std/vec.Vec$other.Row.push": 1,
                "_Worker.build": 2, "___qq_entry": 2, "___qq_init": 2,
            }
            for label, copies in expected.items():
                count = sum(n == label or n.startswith(label + "$") for n in found)
                if count != copies:
                    raise AssertionError((label, copies, count, found))
            for name in ("_walk", "_main"):
                # The function address precedes allocation, the x29/x30 save and mov x29,sp.
                start = found[name]
                pair = struct.unpack_from("<II", data, start + 4)
                assert pair == (0xA9007BFD, 0x910003FD), (name, pair, found)
            for name in ("_std/str.index_of_byte", "_std/str.last_index_of_byte"):
                start = found[name]
                end = min(pos for pos in found.values() if pos > start)
                # Symbol builds should retain the release scan's vector byte comparisons.
                words = struct.iter_unpack("<I", data[start:end])
                if not any(w & 0xFFE0FC00 == 0x6E208C00 for w, in words):
                    raise AssertionError((name, "missing vector compare"))
            if flags == ["--profile"] and sys.platform == "darwin":
                nm = subprocess.check_output(["xcrun", "nm", "-n", exe], text=True, timeout=10)
                commands = subprocess.check_output(["xcrun", "otool", "-l", exe], text=True, timeout=10)
                ranges = sampling.direct_text_ranges(nm, commands)
                for name in ("walk", "main"):
                    if not any(name in labels for _, labels in ranges.values()):
                        raise AssertionError((name, ranges))
            if shutil.which("llvm-nm"):
                names = subprocess.check_output(["llvm-nm", "--defined-only", exe], text=True, timeout=10)
                assert "_walk" in names and "_main" in names, names
            if shutil.which("codesign"):
                subprocess.run(["codesign", "--verify", exe], check=True, timeout=10)
    print("PASS optimized ARM64 Mach-O local symbols and frame records")


if __name__ == "__main__":
    main()
