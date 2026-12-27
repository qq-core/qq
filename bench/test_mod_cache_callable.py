#!/usr/bin/env python3
"""Check cached OwnedFn contracts against fresh semantic checks."""
import argparse
import os
from pathlib import Path
import tempfile

from test_mod_cache_check import ROOT, Trial, change


def check(trial):
    # An unchanged body cannot validate a changed callable error contract.
    source = ("id(cb OwnedFn(uint) uint!bad(uint)) (OwnedFn(uint) uint!bad(uint)): cb\n"
              "main() int: 8\n")
    change(trial.main, source)
    success = trial.compare()
    records = trial.records("graph")
    assert len(records) == 1, "expected a checked graph for the valid OwnedFn contract"
    graph, = records
    os.utime(graph, ns=(0, 0))
    for marker in trial.records("ok"):
        marker.unlink()
    assert trial.check() == success and graph.stat().st_mtime_ns == 0

    change(trial.main, source.replace("bad(uint)) (", "bad(byte)) ("))
    invalid = trial.compare(1)
    assert b"E116" in invalid[1] and graph.stat().st_mtime_ns == 0
    change(trial.main, source)
    assert trial.compare() == success


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_check_callable_") as tmp:
        check(Trial(Path(tmp).resolve(), args.qq.resolve()))
    print("PASS checked OwnedFn contracts")


if __name__ == "__main__":
    main()
