#!/usr/bin/env python3
"""Check source lines at AArch64 calls and keep cleanup locations distinct."""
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
TARGET = "aarch64-linux"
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

main() uses io state:
 print_u(blend(args_len(),second))
 print_u(replace(args_len()))
 print_nested(closed)

mut closed=0

struct Resource: n uint
Resource.close() uses state:
 closed=closed*10+n

owned(n uint) Resource: Resource{n}

touch(n uint) uint uses io:
 print_u(n+40)
 n+1

observe(n uint) uses io state:
 print_u(n+50)
 closed=closed*10+3

replace(n uint) uint uses io state:
 r=owned(n)
 if n!=0:
  r=(
   owned(touch(n))
  )
 defer:
  observe(n)
 return (
  touch(r.n)
 )

print_nested(n uint) uses io:
 print_u(
  first(n)
 )
"""
RESULT = '11\n4\n16\n41\n42\n51\n3\n142\n134\n'


def require(condition, details):
    if not condition:
        raise ValueError(details)


def run(*args, cwd):
    return subprocess.run(args, cwd=cwd, text=True, check=True, capture_output=True, timeout=60)


def decoded_calls(image):
    data = image.read_bytes()
    sections = run("readelf", "--wide", "--sections", image, cwd=image.parent).stdout
    text = re.search(r"\.text\s+PROGBITS\s+([\da-f]+)\s+([\da-f]+)\s+([\da-f]+)\b", sections)
    require(text, sections)
    vma, offset, size = (int(field, 16) for field in text.groups())
    symbols = run("readelf", "--wide", "--syms", image, cwd=image.parent).stdout
    funcs = {name: (int(pc, 16), int(count)) for pc, count, name in re.findall(
        r"(?m)^\s*\d+:\s+([\da-f]+)\s+(\d+)\s+FUNC\s+\w+\s+\w+\s+\d+\s+(\S+)$", symbols)}
    names = {pc: name for name, (pc, _) in funcs.items()}
    calls = {}
    for name in ("blend", "replace", "first", "print_nested"):
        start, count = funcs[name]
        require(vma <= start and start + count <= vma + size and count > 0 and count % 4 == 0, (name, funcs))
        begin = offset + start - vma
        words = [word for word, in struct.iter_unpack("<I", data[begin:begin + count])]
        rows = []
        for i, word in enumerate(words):
            pc = start + 4 * i
            if word >> 26 == 0b100101:  # BL (signed word displacement)
                disp = (word & 0x3ffffff) - ((word & 0x2000000) << 1)
                target = pc + 4 * disp
                rows.append((pc, names.get(target, hex(target))))
            elif word & 0xfffffc1f == 0xd63f0000:  # BLR
                rows.append((pc, "indirect"))
        if name == "blend":
            require(words[-1] == 0xd65f03c0, (name, words[-1]))  # RET X30
            rows.append((start + count - 4, "return"))
        calls[name] = rows
    return calls


def check_lines(image):
    calls = decoded_calls(image)
    nested = calls["blend"]
    require([name for _, name in nested] == ["first", "indirect", "record", "return"], nested)
    # Cleanup calls must retain the assignment or return line after nested values are emitted.
    cleanup = [(pc, name) for pc, name in calls["replace"] if name in ("touch", "Resource.close")]
    require(cleanup and cleanup[0][1] == "touch", cleanup)
    writer = calls["first"]
    runtime = calls["print_nested"]
    require(len(writer) == 1 and [name for _, name in runtime] == ["first", writer[0][1]], (writer, runtime))
    items = nested + runtime + cleanup
    result = run("addr2line", "-s", "-e", image, *(hex(pc) for pc, _ in items), cwd=image.parent)
    lines = result.stdout.splitlines()
    require(lines[:4] == [f"calls.qq:{line}" for line in (15, 16, 14, 18)], (image, nested, lines[:4]))
    require(len(lines) == len(items) and not result.stderr, (image, lines, result.stderr))
    require(lines[4:6] == ["calls.qq:55", "calls.qq:54"], (image, runtime, lines[4:6]))
    cleanup_lines = {
        name: {line for (_, key), line in zip(cleanup, lines[6:], strict=True) if key == name}
        for name in ("touch", "Resource.close")
    }
    require(cleanup_lines == {"touch": {"calls.qq:45", "calls.qq:50"},
                              "Resource.close": {"calls.qq:44", "calls.qq:48"}}, (image, cleanup_lines))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    args = parser.parse_args()
    if not all(shutil.which(tool) for tool in ("readelf", "addr2line")):
        print("SKIP AArch64 ELF call lines, requires readelf and addr2line")
        return
    runner = direct_runner(TARGET, ROOT)
    os.environ.setdefault("QQ_STD", str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq-a64-call-lines-") as temp:
        root = Path(temp).resolve()
        (root / "calls.qq").write_text(SOURCE)
        for mode, flags in (("profile", ("--profile",)),
                            ("profile-stripped", ("--profile", "--strip-traps")),
                            ("release-debug", ("--release", "-g"))):
            image = root / mode
            build = run(args.qq.resolve(), "build", "-t", TARGET, *flags, "--verify-output", "--receipt", "-",
                        "-o", image, "calls.qq", cwd=root)
            verified_artifact(build.stdout, image, TARGET, True)
            check_lines(image)
            if runner is not None:
                guest = run(*runner, image, cwd=root)
                require((guest.stdout, guest.stderr) == (RESULT, ""), (image, guest))
    label = "native" if runner == () else " ".join(runner) if runner else "ELF inspection only"
    print(f"PASS AArch64 optimized ELF call and cleanup lines ({label})")


if __name__ == "__main__":
    main()
