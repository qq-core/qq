#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check the direct Win64 live child ABI and emitted UTF-16 path terminator."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "bench" / "fixtures"
PROFILES = (("debug", ()), ("release", ("--release",)))


def pe_code(data):
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    assert data[:2] == b"MZ" and data[pe:pe + 4] == b"PE\0\0", "expected a PE image"
    machine, count, _, _, _, optional, _ = struct.unpack_from("<HHIIIHH", data, pe + 4)
    assert machine == 0x8664, f"unexpected PE machine {machine:#x}"
    for off in range(pe + 24 + optional, pe + 24 + optional + count * 40, 40):
        if data[off:off + 8].rstrip(b"\0") == b".text":
            _, _, size, pos = struct.unpack_from("<IIII", data, off + 8)
            assert 0 < pos < pos + size <= len(data), "PE code outside image"
            return data[pos:pos + size]
    raise AssertionError("missing PE code section")


def check_path_terminator(data):
    # The strict path converter reserves exactly one final UTF-16 unit.
    # xor ecx,ecx and mov WORD PTR [rdi+rax*2],cx.
    code = pe_code(data)
    assert code.count(bytes.fromhex("31 c9 66 89 0c 47")) == 1, "missing 16-bit UTF-16 path terminator"


def build(compiler, sdk, directory, suffix, check_width=True):
    settings = dict(os.environ, QQ_STD=str(sdk), QQ_NO_CACHE="1")
    programs = []
    for name, flags in PROFILES:
        exe = directory / f"{name}-{suffix}.exe"
        receipt = directory / f"{name}-{suffix}.json"
        subprocess.run(
            [compiler, "build", "-t", "x86_64-windows", *flags, "--verify-output", "--receipt", receipt,
             "-o", exe, FIXTURES / "win_child_proc.qq"],
            env=settings, check=True, timeout=60,
        )
        data = exe.read_bytes()
        proof = json.loads(receipt.read_bytes())
        assert proof["target"] == "x86_64-windows" and proof["backend_verified"], proof
        assert proof["release"] is bool(flags), proof
        assert proof["artifact_sha256"] == hashlib.sha256(data).hexdigest(), proof
        if check_width:
            check_path_terminator(data)
        programs.append(exe)
    return programs


def execute(args, directory, programs, baseline):
    runner = []
    settings = dict(os.environ)
    server = None
    if os.name != "nt":
        wine = args.wine or shutil.which("wine64") or Path("/usr/lib/wine/wine64")
        if not Path(wine).is_file():
            return False
        runner = [Path(wine).resolve()]
        prefix = args.wineprefix or settings.get("WINEPREFIX")
        settings.update(WINEPREFIX=str(Path(prefix).resolve() if prefix else directory / "wine"),
                        WINEDEBUG="-all", WINEARCH="win64")
        if not prefix:
            server = shutil.which("wineserver")
    child = directory / "child 雪.exe"
    cc = args.cc or shutil.which("x86_64-w64-mingw32-gcc")
    if args.child:
        shutil.copyfile(args.child, child)
    elif cc:
        subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", "-municode",
                        FIXTURES / "win_child_proc.c", "-o", child], check=True, timeout=60)
    else:
        return False
    (directory / "cwd λ").mkdir()
    try:
        for exe, want in [(p, 10) for p in baseline] + [(p, 0) for p in programs]:
            result = subprocess.run([*runner, child, f".\\{exe.name}"], cwd=directory, env=settings,
                                    capture_output=True, timeout=80)
            assert result.returncode == want, (exe.name, result.returncode, result.stdout, result.stderr)
            print(f"{exe.name} exit {result.returncode}")
    finally:
        if server:
            subprocess.run([server, "-k"], env=settings, capture_output=True, timeout=15)
    return True


def main():
    if not __debug__:
        raise SystemExit("This suite requires Python assertions.")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qq", type=Path, default=ROOT / "bin" / ("qq.exe" if os.name == "nt" else "qq"))
    ap.add_argument("--std", type=Path, default=ROOT / "std")
    ap.add_argument("--baseline", type=Path, help="compiler built without the direct hooks")
    ap.add_argument("--cc", help="MinGW C compiler for the independent child fixture")
    ap.add_argument("--child", type=Path, help="prebuilt independent child fixture")
    ap.add_argument("--wine", type=Path)
    ap.add_argument("--wineprefix", type=Path)
    ap.add_argument("--allow-build-only", action="store_true")
    args = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_win_child_") as temp:
        root = Path(temp)
        sdk = args.std.resolve()
        programs = build(args.qq.resolve(), sdk, root, "candidate")
        print("PASS verified Win64 PE and 16-bit path terminator in debug and release")
        baseline = build(args.baseline.resolve(), sdk, root, "baseline", check_width=False) if args.baseline else []
        if execute(args, root, programs, baseline):
            print("PASS Unicode argv and cwd, selected inheritance, binary streams, wait and termination")
        elif args.allow_build_only:
            print("Runtime checks skipped. They require Windows or Wine and the MinGW child fixture.")
        else:
            ap.error("runtime checks require Windows or Wine and a MinGW compiler or prebuilt child fixture")


if __name__ == "__main__":
    main()
