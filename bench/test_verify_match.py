#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check match fallthrough, return summaries and exhaustive arms in the verifier."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from direct_host import unique_fields

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """\
enum Side: left,right
enum Item: first(uint),last(uint)

early(x uint) uint ens ret==9:
 match x {1: return 9}
 8

store(x uint) uint ens ret==9:
 n=8
 match x {1: n=9}
 n

scrutinee(x uint) uint ens ret==9:
 n=9
 match (if x==0 {n=8;x} else {x}) {1: n=9}
 n

direct(x uint) uint ens ret==9: return match x {1: 9}
tail(x bool) uint ens ret==9: match x {true: 9}
raw(x const *Side) uint ens ret==9:
 match x {.left | .right: return 9}
 8

partial(x uint) uint: match x {1: 9}
caller(x uint) uint ens ret==9: partial(x)

zero(x uint) uint ens ret<=9: match x {1: 9}
wild(x uint) uint ens ret==9: match x {1 | _: 9}
boolean(x bool) uint ens ret==9: match x {true | false: 9}
tagged(x const *Item) uint ens ret==9: match x {.first(n) | .last(n): 9}
main() {}
"""


def check(qq, work):
    source = work / "match.qq"
    source.write_text(SOURCE, encoding="utf-8")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")

    def report(command, status, *flags):
        args = [qq, command, "--json", *flags, source.name]
        result = subprocess.run(args, cwd=work, env=settings, capture_output=True, timeout=30)
        if result.returncode != status or result.stderr:
            raise AssertionError(result)
        return json.loads(result.stdout, object_pairs_hook=unique_fields)

    verified = report("verify", 0, "--smt-dir", "goals")
    rows = Counter((r["fn"], r["kind"], r["status"]) for r in verified["obligations"])
    # Both the selected arm and the implicit zero satisfy the bound in zero().
    proved = ("early", "direct", "tail", "raw", "zero", "zero", "wild", "boolean", "tagged")
    unknown = ("early", "store", "scrutinee", "direct", "tail", "raw", "caller")
    expected = Counter((name, "ens", "proved") for name in proved)
    expected.update((name, "ens", "unknown") for name in unknown)
    if rows != expected:
        raise AssertionError((rows - expected, expected - rows))

    # Both postconditions must constrain the same result that the goal reads.
    bindings = []
    for path in (work / "goals").glob("zero_ens_s*.smt2"):
        goal = path.read_text(encoding="utf-8")
        match = re.search(r"\(assert \(= (v_\d+(?:_\d+)?) #x([0-9a-f]{16})\)\)", goal)
        if not match or f"(bvule {match[1]} #x0000000000000009)" not in goal:
            raise AssertionError(goal)
        bindings.append(int(match[2], 16))
    if sorted(bindings) != [0, 9]:
        raise AssertionError(bindings)

    # An opaque call has no known value. It must not inherit an implicit zero.
    caller, = (work / "goals").glob("caller_ens_s*.smt2")
    goal = caller.read_text(encoding="utf-8")
    if re.search(r"\(assert \(= v_\d+(?:_\d+)? #x0000000000000000\)\)", goal):
        raise AssertionError(goal)

    safety = report("safety", 1, "--require-proved")
    if (safety["ok"] is not False or safety["policy_failures"] != ["--require-proved"]
            or safety["root_unresolved_obligations"] != len(unknown)
            or safety["unresolved_obligations"] != len(unknown)):
        raise AssertionError(safety)

    source.write_text("enum Empty {}\nread(x Empty) uint ens ret==9:\n match x {}\n 8\nmain() {}\n", encoding="utf-8")
    empty = report("verify", 1)
    if [(r["fn"], r["kind"], r["status"]) for r in empty["obligations"]] != [("read", "ens", "disproved")]:
        raise AssertionError(empty)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-verify-match-") as tmp:
        check(args.qq.resolve(), Path(tmp))
    print("Verifier checks both selected and unmatched paths")


if __name__ == "__main__":
    main()
