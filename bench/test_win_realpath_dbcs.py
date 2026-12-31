#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check exact Win64 real_path bytes and reopen CP932 filenames."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import verified_artifact
from test_win_read_dir_dbcs import windows_runner

ROOT = Path(__file__).resolve().parents[1]
SOURCE = r'''import std/fs
import std/io
import std/os
import std/str

probe(label,path str) int uses io alloc:
 use before = fs.read_all(path) !_: { io.println(f"{label} input failed"); return 1 }
 use resolved = fs.real_path(path) !_: { io.println(f"{label} resolution failed"); return 2 }
 io.println(f"{label} {resolved.as_str()}")
 use after = fs.read_all(resolved.as_str()) !_: { io.println(f"{label} reopen failed"); return 3 }
 if before.as_str() != label || after.as_str() != label: return 4
 0

main() int uses io alloc:
 result = probe("ascii", "plain\\file.txt")
 result += probe("trail", "mix\\solo\x83\x5c.dat")
 result += probe("pair", "mix\\pair\x83\x83\\leaf.txt")
 use cwd = os.cwd() !_: return 10
 use ext = str.buf_from("\\\\?\\")
 for c in cwd.as_str(): ext.push_byte(if c == '/': '\\' else: c)
 ext.push("\\mix\\after\x95\x5c\\then\x83\x83\\leaf.txt")
 result += probe("extended", ext.as_str())
 use missing = fs.real_path("known-missing.txt") !_: return result
 11
'''
FILES = {
    "ascii": b"plain/file.txt",
    "trail": b"mix/solo\x83\x5c.dat",
    "pair": b"mix/pair\x83\x83/leaf.txt",
    "extended": b"mix/after\x95\x5c/then\x83\x83/leaf.txt",
}


def check(qq, qqc, sdk, root, wine, allow_no_wine):
    source = root / "realpath.qq"
    source.write_text(SOURCE, encoding="ascii")
    profiles = [("debug", ()), ("release", ("--release",))]
    env = dict(os.environ, QQ_STD=str(sdk), QQ_NO_CACHE="1")
    cc = shutil.which("gcc" if os.name == "nt" else "x86_64-w64-mingw32-gcc")
    builds = []
    for name, flags in profiles:
        exe, receipt = (root / f"{name}{suffix}" for suffix in (".exe", ".json"))
        subprocess.run([qq, "build", "-t", "x86_64-windows", *flags, "--verify-output",
                        "--receipt", receipt, "-o", exe, source], env=env, check=True, timeout=50)
        verified_artifact(receipt.read_bytes(), exe, "x86_64-windows", bool(flags))
        builds.append(exe)
        if cc:
            for tag, compiler in (("stage0", qqc), ("selfhost", qq)):
                generated = root / f"{tag}-{name}.c"
                binary = generated.with_suffix(".exe")
                subprocess.run([compiler, "build", "-t", "c11", *flags, "-o", generated, source],
                               env=env, check=True, timeout=50)
                subprocess.run([cc, "-std=c11", "-O2", "-Werror=implicit-function-declaration",
                                generated, "-o", binary], check=True, timeout=60)
                builds.append(binary)
    if not cc:
        print("SKIP Windows C11 real_path requires MinGW")
    if os.name != "nt" and allow_no_wine and wine is None and not shutil.which("wine64"):
        if not Path("/usr/lib/wine/wine64").is_file():
            print("PASS verified Win64 real_path debug and release builds. Wine unavailable for CP932 execution.")
            return
    runner, settings, server = windows_runner(root, wine)
    try:
        failures = []
        for exe in builds:
            name = exe.stem
            case_dir = (root / "wine" / "drive_c" if runner else root) / f"realpath-{name}"
            for label, raw in FILES.items():
                path = case_dir / raw.decode("cp932")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(label.encode("ascii"))
            base = (f"C:/realpath-{name}" if runner else case_dir.as_posix()).encode("cp932")
            expected = [label.encode("ascii") + b" " + base + b"/" + raw for label, raw in FILES.items()]
            output = subprocess.run([*runner, exe], cwd=case_dir, env=settings,
                                    capture_output=True, timeout=40)
            if output.returncode or output.stderr or output.stdout.splitlines() != expected:
                failures.append(f"{name} exit {output.returncode}\n{output.stdout!r}\n{output.stderr!r}")
        if failures:
            raise AssertionError("\n".join(failures))
    finally:
        if server and Path(server).is_file():
            subprocess.run([server, "-k"], env=settings, capture_output=True, timeout=15)
    print(f"PASS {len(builds) * len(FILES)} exact Win64 real_path byte comparisons and reopens")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / ("qq.exe" if os.name == "nt" else "qq"))
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release" / ("qqc.exe" if os.name == "nt" else "qqc"))
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--wine", type=Path)
    parser.add_argument("--allow-no-wine", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_win_realpath_") as tmp:
        check(args.qq.resolve(), args.qqc.resolve(), args.std.resolve(), Path(tmp).resolve(), args.wine, args.allow_no_wine)
