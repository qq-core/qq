#!/usr/bin/env python3
"""Check optimized RV64 line rows at both direct and indirect call instructions."""
import argparse
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile

from direct_host import direct_runner, verified_artifact

ROOT = Path(__file__).resolve().parents[1]
TARGET = "riscv64-linux"
SOURCE = """first(n uint) uint uses io:
 print_u(n+10)
 n+2

second(n uint) uint:
 if n!=0: return n+3
 6

record(x,y uint) uint uses io:
 print_u(y)
 x+y

blend(n uint,f fn(uint) uint) uint uses io:
 v=record(
  first(n),
  f(n)
 )
 v+9

main() uses io:
 print_u(blend(args_len(),second))
"""
RESULT = "11\n4\n16\n"


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def run(*args, cwd):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True, timeout=60)


def signed(value, bits):
    return value - ((value >> (bits - 1)) << bits)


def inspect(image):
    sections = run("readelf", "-WS", image, cwd=image.parent).stdout
    text = re.search(r"\.text\s+PROGBITS\s+([\da-f]+)\s+([\da-f]+)\s+([\da-f]+)\b", sections)
    require(text, sections)
    vma, offset, size = (int(field, 16) for field in text.groups())
    symbols = run("readelf", "-Ws", image, cwd=image.parent).stdout
    funcs = {name: (int(pc, 16), int(count)) for pc, count, name in re.findall(
        r"(?m)^\s*\d+:\s+([\da-f]+)\s+(\d+)\s+FUNC\s+\w+\s+\w+\s+\d+\s+(\S+)$", symbols)}
    start, count = funcs["blend"]
    require(vma <= start and start + count <= vma + size and count > 0 and count % 4 == 0, funcs)
    begin = offset + start - vma
    words = [word for word, in struct.iter_unpack("<I", image.read_bytes()[begin:begin + count])]
    calls = []
    setups = []
    for i, word in enumerate(words):
        if word & 0x7fff != 0x00e7:  # JALR with ra as destination
            continue
        pc = start + 4 * i
        prev = words[i - 1] if i else 0
        if prev & 0x7f == 0x17 and (prev >> 7) & 31 == (word >> 15) & 31:  # AUIPC and its use
            setups.append(pc - 4)
            callee = (pc - 4 + signed(prev & 0xfffff000, 32) + signed(word >> 20, 12)) & ~1
        else:
            callee = None
        calls.append((pc, callee))
    require([callee for _, callee in calls] == [funcs["first"][0], None, funcs["record"][0]], calls)
    require(words[-1] == 0x00008067, words[-1])  # Return through ra
    addresses = [pc for pc, _ in calls] + [start + count - 4, setups[0]]
    result = run("addr2line", "-s", "-e", image, *map(hex, addresses), cwd=image.parent)
    expected = ["calls.qq:15", "calls.qq:16", "calls.qq:14", "calls.qq:18", "calls.qq:14"]
    require(result.stdout.splitlines() == expected and not result.stderr, (image, addresses, result.stdout))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    args = parser.parse_args()
    if not all(shutil.which(tool) for tool in ("readelf", "addr2line")):
        print("SKIP RV64 ELF call lines, requires readelf and addr2line")
        return
    runner = direct_runner(TARGET, ROOT)
    os.environ.setdefault("QQ_STD", str(ROOT / "std"))
    modes = {
        "profile": ("--profile",),
        "profile-stripped": ("--profile", "--strip-traps"),
        "release-debug": ("--release", "-g"),
    }
    with tempfile.TemporaryDirectory(prefix="qq-rv64-call-lines-") as temp:
        root = Path(temp).resolve()
        (root / "calls.qq").write_text(SOURCE)
        for mode, flags in modes.items():
            image = root / mode
            build = run(args.qq.resolve(), "build", "-t", TARGET, *flags, "--verify-output", "--receipt", "-",
                        "-o", image, "calls.qq", cwd=root)
            verified_artifact(build.stdout, image, TARGET, True)
            inspect(image)
            if runner is not None:
                guest = run(*runner, image, cwd=root)
                require((guest.stdout, guest.stderr) == (RESULT, ""), (image, guest))
    label = "native" if runner == () else " ".join(runner) if runner else "ELF inspection only"
    print(f"PASS RV64 optimized ELF call lines ({label})")


if __name__ == "__main__":
    main()
