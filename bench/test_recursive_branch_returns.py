#!/usr/bin/env python3
"""Infer recursive branch results from a concrete peer."""

import argparse
import json
from pathlib import Path
import tempfile

from test_branch_peer_inference import ROOT, run

BRANCHES = """through_if(k uint):
 if k == 0: through_if(1)
 else: none ?? 11

through_match(k uint):
 match k:
  1: 13
  _: through_match(1)

factorial(k uint):
 if k != 0: factorial(k-1) * k
 else: 1

first(k uint):
 if k != 0: second(k-1) + 1
 else: 0

second(k uint):
 if k != 0: first(k-1) + 2
 else: 0

step(k uint):
 if k != 0: step(k-1) + 1.5
 else: 0.5

struct Picker<T>: n T
Picker<T>.pick(k uint):
 if k == 0: self.pick(1)
 else: n

main() uint:
 if factorial(5) != 120 || first(3) != 4 || second(3) != 5: return 1
 if step(2) != 3.5: return 1
 picker = Picker<uint>{n=17}
 if through_if(0) != 11 || through_match(0) != 13 || picker.pick(0) != 17: return 1
 0
"""
VOID = """bump(k uint, counter *uint):
 if k == 0: bump(1, counter)
 else: *counter += 1

main() uint:
 n = 0
 bump(0, &n)
 if n != 1: return 1
 0
"""
UNRESOLVED = """cycle(k uint): 1 + cycle(k)
main(): _ = cycle(1)
"""
FLOAT_CYCLE = """cycle(k uint): 1.5 + cycle(k)
main(): _ = cycle(1)
"""
VOID_ARG = """consume(k uint) {}
bump(k uint):
 if k == 0: consume(bump(1))
 else: return

main() { bump(0) }
"""
VOID_ARM = """nop() void {}
probe(k uint):
 if k == 0: probe(1)
 elif k == 1: nop()
 else: none ?? 11

main() uint:
 if probe(0) != 11: return 1
 0
"""


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    cli.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = cli.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-recursive-tail-") as raw:
        project = Path(raw)
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            for name, text in (("branches", BRANCHES), ("void", VOID)):
                source = project / f"{name}.qq"
                source.write_text(text, encoding="utf-8")
                for target in ("interp", "native"):
                    result = run(exe, source, "run", "-t", target)
                    assert result.returncode == 0, (exe, name, target, result)
            for name, text, line in (("void_arg", VOID_ARG, 3), ("void_arm", VOID_ARM, 8),
                                     ("unresolved", UNRESOLVED, 1), ("float_cycle", FLOAT_CYCLE, 1)):
                source = project / f"{name}.qq"
                source.write_text(text, encoding="utf-8")
                result = run(exe, source, "check", "--json")
                assert result.returncode == 1 and result.stdout, (exe, name, result)
                row = json.loads(result.stdout)
                errors = [(e["code"], e["line"]) for e in row["errors"]]
                assert not row["ok"] and errors == [("E116", line)], (exe, name, row)
    print("PASS recursive branch return inference in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
