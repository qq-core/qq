#!/usr/bin/env python3
"""Check that both C11 compilers preserve raw file bytes on Windows."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = b"A\r\nB\x1aC\x00D"
PROGRAM = r'''import std/fs

const PAYLOAD = "A\r\nB\x1aC\x00D"
main() int!open|read|write uses io alloc:
 if arg(1)=="read":
  data=fs.read_all("raw.in")?
  return if data.as_str()==PAYLOAD: 0 else: 7
 if arg(1)=="append":
  f=fs.open_append("raw.out")?
  f.write_all(PAYLOAD)?
 else:
  fs.write_all("raw.out",PAYLOAD)?
 0
'''


def run(argv, tmp, settings):
    return subprocess.run(argv, cwd=tmp, env=settings, capture_output=True, timeout=60)


def build(argv, tmp, settings):
    result = run(argv, tmp, settings)
    if result.returncode:
        raise AssertionError((argv, result.returncode, result.stdout, result.stderr))


def check_binary(argv, tmp, settings):
    raw_in, raw_out = tmp / "raw.in", tmp / "raw.out"
    raw_in.write_bytes(PAYLOAD)
    failures = []
    result = run([*argv, "read"], tmp, settings)
    if result.returncode:
        failures.append(("read bytes", result.returncode, result.stderr))
    for mode in ("write", "append"):
        raw_out.write_bytes(b"prefix")
        result = run([*argv, mode], tmp, settings)
        want = (b"prefix" if mode == "append" else b"") + PAYLOAD
        if result.returncode or raw_out.read_bytes() != want:
            failures.append((mode, result.returncode, result.stderr, raw_out.read_bytes(), want))
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    native = os.name == "nt"
    parser.add_argument("--cc", default="gcc" if native else "x86_64-w64-mingw32-gcc")
    args = parser.parse_args()
    cc = shutil.which(args.cc)
    if cc is None:
        parser.error(f"MinGW C compiler {args.cc!r} was not found")
    runner = []
    if not native:
        wine = Path(shutil.which("wine64") or "/usr/lib/wine/wine64")
        if not wine.is_file():
            parser.error("Wine64 is required when running outside Windows")
        runner = [wine]
    with tempfile.TemporaryDirectory(prefix="qq_win_file_bytes_") as scratch:
        tmp = Path(scratch).resolve()
        env = dict(os.environ, QQ_STD=str(args.std.resolve()), QQ_NO_CACHE="1")
        if runner:
            env.update(WINEDEBUG="-all", WINEARCH="win64")
            env.setdefault("WINEPREFIX", str(tmp / "wine"))
        source, generated, binary = tmp / "fixture.qq", tmp / "fixture.c", tmp / "fixture.exe"
        source.write_text(PROGRAM, encoding="ascii")
        failures = {}
        for name, compiler in (("Stage 0", args.stage0), ("Selfhost", args.selfhost)):
            build([compiler.resolve(), "build", "--release", "-t", "c11", "-o", generated, source], tmp, env)
            build([cc, "-std=c11", "-O2", generated, "-o", binary], tmp, env)
            if problems := check_binary([*runner, binary], tmp, env):
                failures[name] = problems
            else:
                print(f"PASS {name} C11 file read, truncate/write and append preserve bytes")
        if failures:
            raise AssertionError(failures)


if __name__ == "__main__":
    main()
