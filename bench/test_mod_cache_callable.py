#!/usr/bin/env python3
"""Check cached callable contracts against fresh semantic checks."""
import argparse
import os
from pathlib import Path
import tempfile

from test_mod_cache_check import ROOT, Trial, change, require, require_running_image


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


def adapter_overlay(trial):
    # The conversion and its target are in different modules. Only the
    # arithmetic inside a third module can reuse the adapter unchanged.
    caller = "import side\nmain() uint:\n f Fn(uint) uint=side.target\n f(4)\n"
    target = "import core\ntarget(v uint) uint: core.mix(v)+6\n"
    helper = "mix(v uint) uint: v+15\n"
    change(trial.main, caller)
    change(trial.side, target)
    change(trial.core, helper)
    trial.compare()
    graph, = trial.records("graph")
    rows = trial.records("qmi")
    require(len(rows) == 3, "expected three checked modules")
    for path in [graph, *rows]:
        os.utime(path, ns=(0, 0))
    change(trial.core, helper.replace("15", "16"))
    trial.compare()
    require(graph.stat().st_mtime_ns == 0 and not any(trial.records("qmi").values()),
            "a scalar edit outside the conversion rewrote the graph")
    change(trial.core, helper.replace("15", "missing"))
    trial.compare(1)
    change(trial.core, helper.replace("15", "900"))
    trial.compare()
    require(graph.stat().st_mtime_ns == 0, "a checked helper edit lost the graph after recovery")

    change(trial.core, helper)
    for path, edit in ((trial.side, target.replace("+6", "+7")), (trial.main, caller.replace("f(4)", "f(5)"))):
        os.utime(graph, ns=(0, 0))
        change(path, edit)
        trial.compare()
        require(graph.stat().st_mtime_ns != 0, "changed adapter endpoint kept the old graph")


def local_adapter(trial):
    source = ("target(v uint) uint: v+2\n"
              "call(v uint) uint:\n f Fn(uint) uint=target\n f(v)\n"
              "mix(v uint) uint: v+4\nmain() uint: call(mix(2))\n")
    change(trial.main, source)
    trial.compare()
    graph, = trial.records("graph")
    for old, new, reuse in (("+4", "+5", True), ("+2", "+3", False), ("f(v)", "f(3)", False),
                            ("=target", "= target", False)):
        change(trial.main, source)
        for marker in trial.records("ok"):
            marker.unlink()
        trial.compare()
        os.utime(graph, ns=(0, 0))
        edit = source.replace(old, new)
        if old == "=target":
            edit = edit.replace("+4", "+5")
        change(trial.main, edit)
        trial.compare()
        require((graph.stat().st_mtime_ns == 0) == reuse, f"unexpected adapter replay for {new!r}")


def main():
    if not __debug__:
        raise SystemExit("this regression requires Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not require_running_image():
        return
    with tempfile.TemporaryDirectory(prefix="qq_check_adapter_") as tmp:
        adapter_overlay(Trial(Path(tmp).resolve(), args.qq.resolve()))
    with tempfile.TemporaryDirectory(prefix="qq_local_adapter_") as tmp:
        local_adapter(Trial(Path(tmp).resolve(), args.qq.resolve()))
    for kind, source, old, new in cases():
        with tempfile.TemporaryDirectory(prefix="qq_check_callable_") as tmp:
            check(Trial(Path(tmp).resolve(), args.qq.resolve()), kind, source, old, new)
        print(f"PASS checked {kind} contracts", flush=True)


if __name__ == "__main__":
    main()
