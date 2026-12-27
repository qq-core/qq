#!/usr/bin/env python3
"""Check when loop invariants run and where their control transfers go."""

import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import direct_runner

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


BREAKS = """main() int:
 n = 0
 for o..4:
  for i..=1 inv (if o == 2 && n >= 36 { break } else { true }):
   n += 1
   if o == 0: break
   if o == 1: continue
   n += 8
  n += 16
 n as int
"""


SRET_INVARIANT = """struct Record {marker uint}
struct Result {code, lo, hi uint}

Record.find(lo,hi uint, checks *uint) ?Result:
 while lo<hi inv (if lo==hi {*checks+=1;true} else {true}):
  return Result{code=self.marker lo hi}
 none

main() int:
 item=Record{marker=19}
 checks=0
 missed=item.find(4,4,&checks)
 if missed!=none: return 90
 if hit=item.find(3,4,&checks): return (hit.code+hit.lo+hit.hi+checks) as int
 99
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
        breaks = root / "breaks.qq"
        breaks.write_text(BREAKS, encoding="utf-8")
        optional = root / "optional.qq"
        optional.write_text(SRET_INVARIANT, encoding="utf-8")
        for flags, expected, expected_breaks in (([], 7, 44), (["--release"], 66, 103)):
            for target in ("interp", "native"):
                expect([qqc, "run", "-t", target, *flags, source], expected)
            for target in ("x86_64-linux", "aarch64-linux", "aarch64", "x86_64-windows"):
                runner = direct_runner(target, ROOT)
                if runner is None:
                    continue
                image = root / (target + (".exe" if target.endswith("windows") else ""))
                fixtures = [(source, expected), (breaks, expected_breaks)]
                if target.startswith("aarch64"):
                    fixtures.append((optional, 26 if flags else 27))
                for fixture, result in fixtures:
                    expect([qq, "build", "-t", target, "--verify-output", *flags, "-o", image, fixture], 0)
                    expect([*runner, image], result)
            if shutil.which("node"):
                expect([qq, "run", "-t", "wasm32", *flags, source], expected)
    print("Loop invariant behavior agrees across available targets in dev and release")


if __name__ == "__main__":
    main()
