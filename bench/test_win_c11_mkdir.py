#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check C11 directory creation on both compilers."""
import argparse
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile

from direct_host import verified_artifact

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-windows"
POSIX = """main() int uses io:
 if mkdir("made/child")!=0: return 1
 if mkdir("made/child")!=0: return 2
 if mkdir("block") != 0: return 3
 if mkdir("block/child")==0: return 4
 if mkdir("")==0: return 5
 0
"""
WINDOWS = """main() int uses io:
 if mkdir("made")!=0: return 1
 if mkdir("made")>=0: return 2
 if mkdir("block")>=0: return 3
 if mkdir("absent/child")>=0: return 4
 if mkdir("made/child")!=0: return 5
 if mkdir("")>=0: return 6
 if mkdir(arg(1))!=0: return 7
 if mkdir(arg(1))>=0: return 8
 0
"""


def checked(argv, case, settings):
    result = subprocess.run(argv, cwd=case, env=settings, capture_output=True,
                            stdin=subprocess.DEVNULL, timeout=90)
    if result.returncode:
        raise AssertionError((argv, result.returncode, result.stdout, result.stderr))


def verify_dirs(case, windows):
    if (case / "block").read_bytes() != b"unchanged" or (case / "absent").exists():
        raise AssertionError(f"unexpected filesystem changes in {case}")
    for name in ("made", "made/child"):
        path = case / name
        if not path.is_dir() or (not windows and stat.S_IMODE(path.stat().st_mode) != 0o700):
            raise AssertionError(f"unexpected directory type or mode: {path}")


def extended(path):
    return "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path


def long_case(case, runner):
    host = case if runner else Path(extended(str(case)))
    parent = host / ("a" * 140) / ("b" * 120)
    parent.mkdir(parents=True)
    leaf = parent / "created"
    guest = extended("Z:" + str(leaf).replace("/", "\\")) if runner else str(leaf)
    if len(guest) <= 260:
        raise AssertionError("extended mkdir fixture must exceed MAX_PATH")
    return host, leaf, guest


def exercise(args, root, cc, windows, runner=()):
    suffix = ".exe" if windows else ".out"
    source = root / ("windows.qq" if windows else "posix.qq")
    source.write_text(WINDOWS if windows else POSIX, encoding="ascii")
    settings = dict(os.environ, QQ_STD=str(args.std.resolve()), QQ_NO_CACHE="1")
    if runner:
        settings.update(WINEDEBUG="-all", WINEARCH="win64")
        settings.setdefault("WINEPREFIX", str(root / "wine"))
    for profile, flags in (("checked", ()), ("release", ("--release",))):
        backends = [("stage0", args.qqc), ("selfhost", args.qq)]
        if windows:
            backends.append(("direct", args.qq))
        for mode, compiler in backends:
            case = root / f"{source.stem}-{profile}-{mode}"
            case.mkdir()
            (case / "block").write_bytes(b"unchanged")
            binary = case / f"fixture{suffix}"
            command = [compiler.resolve(), "build", *flags]
            if mode == "direct":
                receipt = binary.with_suffix(".json")
                checked([*command, "-t", TARGET, "--verify-output", "--receipt", receipt,
                         "-o", binary, source], case, settings)
                verified_artifact(receipt.read_bytes(), binary, TARGET, profile == "release")
            else:
                generated = binary.with_suffix(".c")
                checked([*command, "-t", "c11", "-o", generated, source], case, settings)
                checked([cc, "-std=c11", "-O2", "-Werror=implicit-function-declaration",
                         generated, "-o", binary], case, settings)
            if windows:
                host, leaf, guest = long_case(case, runner)
                try:
                    checked([*runner, binary, guest], case, settings)
                    if not leaf.is_dir():
                        raise AssertionError(f"extended directory missing: {leaf}")
                finally:
                    shutil.rmtree(host / ("a" * 140))
            else:
                checked([binary], case, settings)
            verify_dirs(case, windows)
            print(f"PASS {source.stem} {profile} {mode} mkdir", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    native = os.name == "nt"
    suffix = ".exe" if native else ""
    parser.add_argument("--qq", type=Path, default=ROOT / f"bin/qq{suffix}")
    parser.add_argument("--qqc", type=Path, default=ROOT / f"target/release/qqc{suffix}")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_c11_mkdir_") as directory:
        root = Path(directory).resolve()
        if not native:
            exercise(args, root, shutil.which("cc") or "cc", False)
        cc = shutil.which("gcc" if native else "x86_64-w64-mingw32-gcc")
        wine = Path(shutil.which("wine64") or "/usr/lib/wine/wine64")
        if not cc or (not native and not wine.is_file()):
            print("SKIP Windows C11 mkdir requires MinGW and a Win64 runner")
        else:
            exercise(args, root, cc, True, () if native else (wine,))


if __name__ == "__main__":
    main()
