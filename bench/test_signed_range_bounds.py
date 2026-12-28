#!/usr/bin/env python3
"""Check both endpoints of an unsigned for range before lowering."""

import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
MESSAGE = "signed range bound may be negative. Check that it is nonnegative, then use 'as uint'"
REJECTED = """\
const NEG i8 = -1

upper(n int):
 for i..n: break

lower(n i16):
 for i in n..=2: break

negative_const():
 for i..NEG: break

guarded(n int):
 if n < 0: return
 for i..n: break

narrowed(n word):
 for i..(n as i32): break

overflow(n i8):
 for i..((n & 127) + 1): break
"""
VALID = """\
const START int = 2

masked(n int) int:
 sum int = 0
 for i in START..=(n & 7):
  offset int = i - 4
  sum += offset
 sum

widened(n word) uint:
 for i in (n as int)..=int(n): return i
 0

narrowed(n uint) uint:
 for i..=((n >> 62) as i8):
  if i == 3: return i
 0

variable_mask(n int, mask byte) uint:
 for i in 7..=(n & int(mask)): return i
 0

from_bool(b bool) uint:
 count = 0
 for i in (b as int)..int(b) + 1: count += i + 1
 count

guarded(n int) uint:
 if n < 0: return 0
 sum = 0
 for i..(n as uint): sum += i
 sum

unsigned_edges() bool:
 hi = 0xffff_ffff_ffff_ffff
 visits = 0
 for i in (hi - 1)..=hi:
  if i < hi - 1: return false
  visits++
 visits == 2

explicit(n int) uint:
 for i..(n as uint): return i
 99

signed_offset(offset int) bool: offset == -1

empty_range(n int) bool:
 for i in (n & 7)..(1 as int) inv signed_offset(i - 8): return false
 true

array_bounds(n int) uint:
 a = [3, 5, 7]
 a[n] + a[n..].len

main() int:
 if masked(-1) != 3: return 1
 if widened(0xffff_ffff) != 0xffff_ffff: return 2
 if narrowed(0xffff_ffff_ffff_ffff) != 3: return 3
 if variable_mask(-1, 15) != 7 || variable_mask(-1, 3) != 0: return 4
 if from_bool(true) != 2 || from_bool(false) != 1: return 5
 if guarded(3) != 3 || guarded(-1) != 0: return 6
 if explicit(-1) != 0 || array_bounds(1) != 7: return 7
 if !unsigned_edges() || !empty_range(-1): return 8
 0
"""


def run(exe, path, *args):
    return subprocess.run(
        [str(exe), *args, path.name], cwd=path.parent, capture_output=True,
        text=True, timeout=45, check=False,
    )


def rejected(exe, path, *flags):
    result = run(exe, path, "check", "--json", "--no-cache", *flags)
    if (result.returncode, result.stderr) != (1, ""):
        raise AssertionError(f"{exe}: expected a failed JSON check\n{result}")
    row = json.loads(result.stdout)
    actual = [(e["code"], e["line"], e["col"], e["msg"]) for e in row["errors"]]
    expected = [("E116", line, col, MESSAGE) for line, col in (
        (4, 9), (7, 11), (10, 9), (14, 9), (17, 10), (20, 11),
    )]
    if row["ok"] or actual != expected:
        raise AssertionError(f"{exe}: expected {expected!r}, got {actual!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        bad, good = (Path(tmp) / name for name in ("signed.qq", "proven.qq"))
        bad.write_text(REJECTED, encoding="utf-8")
        good.write_text(VALID, encoding="utf-8")
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            for flags in ([], ["--safety-cfg-cutover"]):
                rejected(exe, bad, *flags)
            for target, flags in (("interp", []), ("interp", ["--release"]), ("native", ["--release"])):
                result = run(exe, good, "run", "-t", target, *flags)
                if result.returncode != 0:
                    raise AssertionError(f"{exe} {target}: {result}")
    print("Signed range diagnostics and unsigned range execution agree")


if __name__ == "__main__":
    main()
