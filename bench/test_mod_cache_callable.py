#!/usr/bin/env python3
"""Check cached callable contracts against fresh semantic checks."""
import argparse
import os
from pathlib import Path
import tempfile

from test_mod_cache_check import ROOT, Trial, change, require_running_image


def cases():
    for kind in ("fn", "Fn"):
        yield (kind,
               f"accept(cb {kind}(uint) uint!bad): _=cb\n"
               f"forward(cb {kind}(uint) uint!bad): accept(cb)\n"
               "main() int: 8\n",
               "bad): accept", "odd): accept")
    yield ("OwnedFn",
           "id(cb OwnedFn(uint) uint!bad(uint)) (OwnedFn(uint) uint!bad(uint)): cb\n"
           "main() int: 8\n",
           "bad(uint)) (", "bad(byte)) (")


def check(trial, kind, source, old, new):
    # An unchanged body cannot validate a changed callable error contract.
    assert source.count(old) == 1
    change(trial.main, source)
    success = trial.compare()
    records = trial.records("graph")
    assert len(records) == 1, f"expected a checked graph for the valid {kind} contract"
    graph, = records
    os.utime(graph, ns=(0, 0))
    for marker in trial.records("ok"):
        marker.unlink()
    assert trial.check() == success and graph.stat().st_mtime_ns == 0

    change(trial.main, source.replace(old, new, 1))
    invalid = trial.compare(1)
    assert b"E116" in invalid[1] and graph.stat().st_mtime_ns == 0
    change(trial.main, source)
    assert trial.compare() == success


def main():
    if not __debug__:
        raise SystemExit("this regression requires Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not require_running_image():
        return
    for kind, source, old, new in cases():
        with tempfile.TemporaryDirectory(prefix="qq_check_callable_") as tmp:
            check(Trial(Path(tmp).resolve(), args.qq.resolve()), kind, source, old, new)
        print(f"PASS checked {kind} contracts", flush=True)


if __name__ == "__main__":
    main()
