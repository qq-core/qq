#!/usr/bin/env python3
"""Check that a loop invariant can transfer to the enclosing loop."""

import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """main() int:
 n = 0
 for o..3:
  n += 1
  ran = false
  for i..=0 inv (if n == 1 && !ran { ran = true; continue } elif ran { break } else { true }):
   n += 4 + o
   ran = true
   continue
  n += 16
 n as int
"""


def expect(command, code):
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    if result.returncode != code:
        raise AssertionError(f"{command!r} returned {result.returncode}, expected {code}\n{result.stderr}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    qq, qqc = args.qq.resolve(), args.qqc.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "invariant.qq"
        source.write_text(PROGRAM, encoding="utf-8")
        for flags, expected in (([], 7), (["--release"], 66)):
            for target in ("interp", "native"):
                expect([qqc, "run", "-t", target, *flags, source], expected)
            if shutil.which("node"):
                expect([qq, "run", "-t", "wasm32", *flags, source], expected)
    print("Loop invariant transfers agree across available targets in dev and release")


if __name__ == "__main__":
    main()
