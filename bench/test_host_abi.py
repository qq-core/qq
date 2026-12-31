#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verify the process ABI query and host-dependent compiler behavior."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from direct_host import direct_runner, matches_target, unique_fields, verified_artifact

ROOT = Path(__file__).resolve().parents[1]
ABIS = {
    "x86_64-linux": (0, 0x1003E),
    "aarch64-linux": (0, 0x100B7),
    "riscv64-linux": (0, 0x100F3),
    "aarch64": (0, 0x200B7),
    "x86_64-windows": (2, 0x3003E),
}
PROGRAM = """import std/io
import std/os

main() int uses io alloc:
 op uint=if os.argv(1)=="query": 0x100 else: 0
 if sys_fs_at(-1,op<<1,"","")!=-2: return 3
 if sys_fs_at(-1,op|(1<<32),"","")!=-2: return 4
 if sys_fs_at(0,op,"","")!=-2: return 5
 if sys_fs_at(-1,op,"a","")!=-2: return 6
 if sys_fs_at(-1,op,"","b")!=-2: return 7
 if sys_fs_at(4294967295,op,"","")!=-2: return 8
 legacy=sys_fs_at(-1,0,"","")
 abi=sys_fs_at(-1,op,"","")
 io.println(f"{legacy} {abi}")
 0
"""


def image_abi(image, *, native=False):
    # The compiler, its C compiler and Python can run different architectures.
    with image.open("rb") as f:
        header = f.read(4096)
    elf = header.startswith(b"\x7fELF")
    if elf and len(header) >= 64 and header[7] not in (0, 3):
        return -2, 0
    for target, abi in ABIS.items():
        if matches_target(header, target):
            if target == "riscv64-linux":
                # Direct static images have zero flags. Native C needs the LP64D float ABI.
                flags = int.from_bytes(header[48:52], "little")
                if (flags or native) and flags & 6 != 4:
                    return 0, 0x10000
            return abi
    # No direct backend for this machine. The C runtime still reports the OS.
    if elf:
        return 0, 0x10000
    if header.startswith(b"MZ"):
        return 2, 0x30000
    if header.startswith(b"\xcf\xfa\xed\xfe"):
        return 0, 0x20000
    raise ValueError(f"unrecognized executable format at {image}")


def check(compiler, root, *, stage0=False):
    source = root / "abi.qq"
    source.write_text(PROGRAM, encoding="utf-8")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), TMPDIR=str(root), QQ_NO_CACHE="1")
    host = image_abi(compiler)
    windows = sys.platform == "win32"
    # The process ABI must still determine the native output name and link flags.
    settings["OS"] = "Linux" if windows else "Windows_NT"

    def run(*args, path=""):
        result = subprocess.run(args, env=dict(settings, PATH=path), cwd=root, capture_output=True, timeout=90)
        if result.returncode or result.stderr:
            raise ValueError((args, result.returncode, result.stdout, result.stderr))
        return result.stdout

    def expect(stdout, route, *abis):
        expected = {b"%d %d" % abi for abi in abis}
        lines = stdout.splitlines()
        if len(lines) != 1 or lines[0] not in expected:
            raise ValueError((route, expected, stdout))

    for release in (False, True):
        mode = ("--release",) if release else ()
        native = root / ("a.exe" if windows else "a.out")
        query = run(compiler, "run", "-t", "interp", *mode, source, "--", "query")
        # Only an unmarked RV64 compiler could be either direct or a soft-float C build.
        expect(query, "interp", host, image_abi(compiler, native=True))
        if stage0:
            run(compiler, "build", "-t", "native", *mode, "-o", native, source, path=os.environ.get("PATH", ""))
            expect(run(native, "query"), "native", image_abi(native, native=True))
            native.unlink()
            continue
        default = "aarch64" if host == ABIS["aarch64"] else "native"
        for target, options in (("native", ("-t", "native")), (default, ())):
            raw = run(compiler, "build", *options, *mode, "--receipt", "-", source, path=os.environ.get("PATH", ""))
            if json.loads(raw, object_pairs_hook=unique_fields)["target"] != target or not native.is_file():
                raise ValueError((target, native, raw))
            expect(run(native, "query"), target, image_abi(native, native=target == "native"))
            native.unlink()
        for target in ABIS:
            output = root / ("app.exe" if target.endswith("windows") else "app")
            opts = (*mode, "--verify-output", "--receipt", "-", "-o", output, source)
            receipt = run(compiler, "build", "-t", target, *opts)
            verified_artifact(receipt, output, target, release)
            runner = direct_runner(target, ROOT)
            if runner is not None:
                expect(run(*runner, output, "query"), "direct", ABIS[target])
            output.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, help="Also check Stage 0 native and interpreter ABI queries")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_host_abi_") as td:
        if args.qqc:
            check(args.qqc.resolve(), Path(td), stage0=True)
        check(args.qq.resolve(), Path(td))
    print("Verified hosted ABI queries and native output selection")
