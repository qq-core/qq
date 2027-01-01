#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compare Win64 manifests for ordinary and extended paths with CP932 names."""
import argparse
import hashlib
import hmac
import os
import shutil
from pathlib import Path
import struct
import subprocess
import tempfile
import zlib

from direct_host import verified_artifact, windows_stderr_matches
from test_win_read_dir_dbcs import windows_runner

ROOT = Path(__file__).resolve().parents[1]

TARGET = "x86_64-windows"
FILES = {"a/x": b"child\0", "a0": b"neighbor", "ソ/ャ/leafソ": b"cp932\xff",
         "ソa": b"", "表/leaf": b"payload", "ァ/leaf": b"second pair"}


def extended(path):
    if path.startswith("\\\\?\\"):
        return path
    return r"\\?\UNC" + path[1:] if path.startswith("\\\\") else "\\\\?\\" + path


def expected_manifest(files):
    records = sorted((name.encode("cp932"), data) for name, data in files.items())
    body = bytearray(b"QHASH001" + struct.pack("<I", len(records)))
    for name, data in records:
        body += struct.pack("<I", len(name)) + name + struct.pack("<Q", len(data))
        body += hashlib.sha256(data).digest() + struct.pack("<I", zlib.crc32(data))
    return body + hmac.digest(b"qq-hash benchmark key", body, "sha256")


def exercise(exe, base, runner, settings):
    drive = base / "wine" / "drive_c" if runner else base
    with tempfile.TemporaryDirectory(prefix="qhash-", dir=drive) as tmp:
        case = Path(tmp)
        win_case = rf"C:\{case.name}" if runner else str(case)
        deep = ("p" * 128, "q" * 132)
        host = case if runner else Path(extended(win_case))
        try:
            for parts in (("short",), deep):
                tree = host.joinpath(*parts)
                for name, data in FILES.items():
                    child = tree.joinpath(*name.split("/"))
                    child.parent.mkdir(parents=True, exist_ok=True)
                    child.write_bytes(data)

            parent = case / "out"
            parent.mkdir()
            dest = parent / "manifest"
            want = expected_manifest(FILES)
            ordinary = win_case + "\\short"
            long = win_case + "\\" + "\\".join(deep)
            output = win_case + "\\out\\manifest"
            runs = (("ordinary", ordinary, output), ("short", extended(ordinary), extended(output)),
                    ("long", extended(long), extended(output)))
            errors = []
            for label, root, out in runs:
                for workers in (1, 2, 64):
                    dest.write_bytes(b"previous")
                    run = subprocess.run([*runner, exe, root, out, str(workers), "--no-fsync"],
                                         cwd=case, env=settings, capture_output=True, timeout=45)
                    matches = dest.is_file() and dest.read_bytes() == want
                    entries = tuple(p.name for p in parent.iterdir())
                    if (run.returncode or run.stdout or not matches or entries != (dest.name,)
                            or not windows_stderr_matches(runner, run.stderr)):
                        errors.append((label, workers, run.returncode, run.stdout, run.stderr,
                                       f"manifest_match={matches}", entries))
                    elif run.stderr:
                        print(f"{label} {workers} manifest_match={matches} {run.stderr!r}")
            return errors

        finally:
            if not runner and host.joinpath(deep[0]).exists():
                shutil.rmtree(host / deep[0])


def check(qq, sdk, root, wine, allow_no_wine):
    if (os.name != "nt" and allow_no_wine and wine is None and not shutil.which("wine64")
            and not Path("/usr/lib/wine/wine64").is_file()):
        runner, settings, server = None, None, None
    else:
        runner, settings, server = windows_runner(root, wine)
    exe, receipt = root / "hash.exe", root / "hash.json"
    try:
        subprocess.run([qq, "build", "--release", "-t", TARGET, "--verify-output",
                        "--receipt", receipt, "-o", exe, ROOT / "bench/apps/hash/hash.qq"],
                       cwd=root, env=dict(os.environ, QQ_STD=str(sdk), QQ_NO_CACHE="1"),
                       check=True, timeout=60)
        verified_artifact(receipt.read_bytes(), exe, TARGET, True)
        if runner is None:
            print("PASS verified Win64 build. Wine unavailable for CP932 execution.")
        else:
            errors = exercise(exe, root, runner, settings)
            if errors:
                raise AssertionError(f"Win64 manifest checks failed {errors}")
            print("PASS nine Win64 manifest cases with CP932 file and directory names.")
    finally:
        if server and Path(server).is_file():
            subprocess.run([server, "-k"], env=settings, capture_output=True, timeout=15)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / ("qq.exe" if os.name == "nt" else "qq"))
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--wine", type=Path)
    parser.add_argument("--allow-no-wine", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_win_hash_") as tmp:
        check(args.qq.resolve(), args.std.resolve(), Path(tmp).resolve(), args.wine, args.allow_no_wine)
