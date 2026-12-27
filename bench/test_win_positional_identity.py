#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check that Win64 positional I/O follows an open file identity."""

import argparse
from contextlib import nullcontext
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner, verified_artifact, wine_drive

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """import std/fs

write_only(file fs.File) !io|write uses io:
 assert(file.seek(3,fs.SEEK_SET)?==3)
 assert(file.pwrite("Hi",0)?==2)
 assert(file.seek(0,fs.SEEK_CUR)?==3)
 file.close_checked()?

main() !open|io|read|unsupported|write uses io:
 write_only(fs.create("created")?)?
 write_only(fs.create_excl("exclusive")?)?
 f=fs.open_rw("greeting")?
 assert(f.seek(2,fs.SEEK_SET)?==2)
 buf byte[1]
 assert(f.pread(buf[..],0)?==1&&buf[0]=='H')
 assert(f.pwrite("E",1)?==1)
 assert(f.seek(0,fs.SEEK_CUR)?==2)
 fs.rename("greeting","saved")?
 fs.rename("spare","greeting")?
 buf[0]='?'
 n=f.pread(buf[..],0) !read: 77
 assert((n==1&&buf[0]=='H')||(n==77&&buf[0]=='?'))
 wrote=f.pwrite("J",0) !write: 77
 assert(wrote==1||wrote==77)
 assert(f.seek(0,fs.SEEK_CUR)?==2)
 assert(f.read(buf[..])?==1&&buf[0]=='l')
 other=fs.open_rw("saved")?
 assert(other.try_lock_range(9,1,true)?)
 assert(f.lock_range_conflicts(9,1,true) !io: true)
 other.unlock_range(9,1)?
 other.close_checked()?
 f.close_checked()?
 print_u(wrote)
"""


def check(compiler, work, runner, release):
    work.mkdir()
    source, binary, receipt = (work / p for p in ("rename.qq", "rename.exe", "rename.json"))
    source.write_text(SOURCE, encoding="ascii")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    flags = ["--release"] if release else []
    target = "x86_64-windows"
    subprocess.run([compiler, "build", *flags, "-t", target, "--verify-output", "--receipt", receipt,
                    "-o", binary, source], env=settings, cwd=work, check=True, timeout=60)
    verified_artifact(receipt.read_bytes(), binary, target, release)
    if runner is None:
        return
    (work / "greeting").write_bytes(b"Hello")
    (work / "spare").write_bytes(b"Bye")
    proc = subprocess.run([*runner, binary], env=settings, cwd=work, capture_output=True, timeout=60)
    outcome = proc.stdout.strip()
    assert proc.returncode == 0 and outcome in (b"1", b"77"), (proc.returncode, proc.stdout, proc.stderr)
    assert (work / "greeting").read_bytes() == b"Bye"
    for name in ("created", "exclusive"):
        assert (work / name).read_bytes() == b"Hi"
    expected = b"JEllo" if outcome == b"1" else b"HEllo"
    assert (work / "saved").read_bytes() == expected


def wine_error(message):
    raise RuntimeError(message)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qq", type=Path, required=True)
    ap.add_argument("--wine", type=Path)
    args = ap.parse_args()
    runner = direct_runner("x86_64-windows", ROOT)
    keep_wine = nullcontext()
    if args.wine and runner is None:
        wine = args.wine.resolve()
        runner = (wine,)
        keep_wine = wine_drive(wine, wine_error)
    with keep_wine, tempfile.TemporaryDirectory(prefix="qq_win_positional_identity_") as directory:
        for label, release in (("dev", False), ("release", True)):
            check(args.qq.resolve(), Path(directory) / label, runner, release)
    if runner is None:
        print("PASS both Win64 receipts. Runtime check skipped without a Win64 runner.")
    else:
        print("PASS verified Win64 positional I/O preserves identity and cursor in both profiles.")


if __name__ == "__main__":
    main()
