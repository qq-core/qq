#!/usr/bin/env python3
"""A64 must preserve each asm_u32 instruction before verification and during compaction."""
import argparse
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import tempfile


SOURCE = """first() uses mmio: asm_u32(0xd5033bbf)
second() uses mmio: asm_u32(0xd5033fdf)
main() uses mmio:
 first()
 second()
 asm_u32(0xd503201f)
 asm_u32(0xd503201f)
 asm_u32(0x14000002)
 asm_u32(0xd503205f)
 asm_u32(0xd50320bf)
"""


def check(qq, work):
    src = work / "inline.qq"
    bad = work / "zero.qq"
    src.write_text(SOURCE)
    bad.write_text("main() uses mmio: asm_u32(0)\n")
    # A literal B over WFE must survive even when the optimizer could delete both.
    seq = struct.pack("<5I", 0xd503201f, 0xd503201f, 0x14000002, 0xd503205f, 0xd50320bf)
    for target in ("aarch64-raw", "aarch64-linux", "aarch64"):
        image = work / target
        build = [qq, "build", "--release", "-t", target, "-o", image]
        if target != "aarch64-raw":
            build.append("--verify-output")
        subprocess.run([*build, src], check=True, timeout=30)
        data = image.read_bytes()
        assert seq in data and all(struct.pack("<I", op) in data for op in (0xd5033bbf, 0xd5033fdf)), target
        if target == "aarch64-raw":
            continue
        if target == "aarch64-linux":
            runner = [] if platform.machine() == "aarch64" else ["qemu-aarch64"]
            if not runner or shutil.which(runner[0]):
                subprocess.run([*runner, image], check=True, timeout=10)
        zero = subprocess.run([*build, bad], capture_output=True, text=True, timeout=30)
        assert zero.returncode == 1 and "error[verify-output]" in zero.stderr, zero
        assert image.read_bytes() == data
    print("PASS A64 raw, ELF and Mach-O inline words and rejection of zero encodings in verified images")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-inline-") as tmp:
        check(args.qq.resolve(), Path(tmp))
