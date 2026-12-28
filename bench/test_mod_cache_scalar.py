#!/usr/bin/env python3
"""Compare native builds after edits to scalar and non-scalar literals."""
import argparse
from pathlib import Path
import platform
import tempfile

from test_mod_cache_build import Build, ROOT, change


ENTRY = "import core\nmain() uint:\n a uint[4]=[7,11,13,17]\n a[core.offset() - 1]\n"
SCALAR = """offset() uint:
 n=1
 if (n&1)!=0:
  n += 2
 else:
  n ^= 3
 n
"""
BOUNDS = b"qq trap 0x05 (bounds) at main.qq:4"


def build(trial, code, trap=None):
    cached = trial.compare(exit_code=code, trap=trap)
    assert trial.build(False, "--verify-output") == cached, "verified build differs from cache replay"


def scalar(trial):
    change(trial.main, ENTRY)
    change(trial.core, SCALAR)
    build(trial, 13)
    original = trial.records(pin=True)
    assert len(original) == 3
    change(trial.core, SCALAR.replace("+= 2", "+= 9"))
    build(trial, 1, BOUNDS)
    assert trial.records() == original, "the first scalar edit did not reuse checked records"
    build(trial, 1, BOUNDS)
    assert trial.records() == original, "the repeated scalar edit republished checked records"
    change(trial.core, SCALAR.replace("n=1", "n=3").replace("+= 2", "+= 1"))
    build(trial, 17)
    assert trial.records() == original, "two changed parser sites did not match their checked sites"
    change(trial.core, SCALAR)
    build(trial, 13)
    assert trial.records() == original, "reverting the edit lost the original checked generation"


def mixed(trial):
    source = 'offset() uint:\n n=3\n n ^= 1\n n\nlabel() bool: "on"=="on"\n'
    change(trial.main, "import core\nmain() uint: core.offset()+(if core.label(): 7 else: 0)\n")
    change(trial.core, source)
    build(trial, 9)
    seed = trial.records(pin=True)
    assert len(seed) == 3
    change(trial.core, source.replace("^= 1", "^= 2").replace('"on"==', '"no"=='))
    build(trial, 1)
    assert trial.records() == seed, "one module can contain two independently admitted edits"


def narrow(trial):
    source = "offset() i8: -128\n"
    change(trial.main, "import core\nmain() int: 0-(core.offset() as int)\n")
    change(trial.core, source)
    build(trial, 128)
    seed = trial.records(pin=True)
    assert len(seed) == 3
    change(trial.core, source.replace("128", "127"))
    build(trial, 127)
    assert trial.records() == seed, "a signed scalar edit did not reuse checked records"
    change(trial.core, source.replace("128", "129"))
    diagnostics, _, _ = trial.compare(status=1)
    assert b"E116" in diagnostics[2], diagnostics
    assert trial.records() == seed, "a rejected literal replaced the checked generation"


def fallback(trial, source, before, after, old, new, trap=None):
    change(trial.core, source)
    build(trial, old)
    original = trial.records(pin=True)
    assert len(original) == 3
    change(trial.core, source.replace(before, after))
    build(trial, new, trap)
    assert trial.records() != original, "a non-scalar edit reused the checked generation"


def main():
    if not __debug__:
        raise SystemExit("module cache tests require Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        print("SKIP direct build cache test requires x86-64 Linux")
        return
    cases = (
        ("scalar", scalar, ()),
        ("mixed literals", mixed, ()),
        ("signed narrow", narrow, ()),
        ("call", fallback, ("offset() uint: adjust(2)\nadjust(n uint) uint: n+1\n", "(2)", "(4)", 3, 5)),
        ("checked index", fallback, ("offset() uint:\n a uint[2]=[5,9]\n a[1]\n", "[1]", "[3]", 9, 1,
                                      b"qq trap 0x05 (bounds) at core.qq:3")),
        ("constant", fallback, ("const OFFSET=3\noffset() uint: OFFSET\n", "=3", "=5", 3, 5)),
    )
    for label, case, values in cases:
        with tempfile.TemporaryDirectory(prefix="qq_scalar_edit_") as directory:
            trial = Build(Path(directory).resolve(), args.qq.resolve())
            case(trial, *values)
            print(f"PASS {label}", flush=True)


if __name__ == "__main__":
    main()
