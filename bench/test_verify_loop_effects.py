#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check that loop invariant evaluation preserves independent bounds proofs."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import unique_fields
from verify_receipts import build_probe, build_receipt

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """\
while_effect(data const []uint) uint:
 if data.len < 2: return 0
 cursor=0
 turn=0
 total=0
 while turn < 2 inv (if turn==1 {cursor=1;true} else {true}):
  total+=data[cursor] // retain
  turn++
 total+data[cursor] // retain

range_effect(data const []uint) uint:
 if data.len < 2: return 0
 cursor=0
 total=0
 for turn..2 inv (if turn==1 {cursor=1;true} else {true}):
  total+=data[cursor] // retain
 total+data[cursor] // retain

filtered_effect(data const []uint) uint:
 if data.len < 2: return 0
 cursor=0
 total=0
 for turn..3 if turn!=0 inv (if turn==2 {cursor=1;true} else {true}):
  total+=data[cursor] // retain
 total+data[cursor] // retain

iter_effect(data const []uint) uint:
 if data.len < 2: return 0
 cursor=0
 total=0
 for value in data inv (if value==5 {cursor=1;true} else {true}):
  total+=data[cursor] // retain
 total+data[cursor] // retain

next_turn(count *uint) ?uint uses mem:
 turn=*count
 if turn>=2: return none
 *count=turn+1
 turn

binding_effect(data const []uint) uint uses mem:
 if data.len < 2: return 0
 cursor=0
 count=0
 total=0
 while turn=next_turn(&count) inv (if turn==1 {cursor=1;true} else {true}):
  total+=data[cursor] // retain
 total+data[cursor] // retain

empty_range(data const []uint) uint:
 if data.len < 2: return 0
 cursor=0
 for _..0 inv (if true {cursor++;true} else {true}) inv data[cursor]!=0: // prove
  _=0
 data[cursor] // retain

rejected_filter(data const []uint) uint:
 if data.len < 2: return 0
 cursor=0
 accept=false
 for _..2 if accept inv (if true {accept=true;cursor=1;true} else {true}):
  cursor=1
 data[cursor] // prove

read_invariant(data const []uint,advance bool) uint:
 if data.len < 2: return 0
 cursor=0
 turn=0
 while turn < 2 inv data[cursor]!=0: // retain
  if advance: cursor=1
  turn++
 data[0] // prove

paired_read(data const []uint) uint:
 if data.len < 2: return 0
 total=0
 for turn..=1 inv data[turn]!=0: // prove
  total+=data[0] // prove
 total

terminal_range() uint:
 total=0
 last=0xffff_ffff_ffff_ffff
 for turn in last..=last inv turn==last: // inv prove
  total++
 total

pure_control(data const []uint) uint:
 if data.len < 2: return 0
 cursor=0
 total=0
 for _..2 inv cursor < data.len:
  total+=data[cursor] // prove
 total+data[cursor]+data[0] // prove twice

main() uint uses io mem:
 data uint[2]=[2,5]
 print_u(while_effect(data[..]))
 print_u(range_effect(data[..]))
 print_u(filtered_effect(data[..]))
 print_u(iter_effect(data[..]))
 print_u(binding_effect(data[..]))
 print_u(empty_range(data[..]))
 print_u(rejected_filter(data[..]))
 print_u(read_invariant(data[..],true))
 print_u(paired_read(data[..]))
 print_u(terminal_range())
 print_u(pure_control(data[..]))
 0
"""
# Development evaluates invariants. Release leaves each cursor at zero.
EXPECTED = {
    False: b"12\n12\n12\n12\n12\n5\n2\n2\n4\n1\n8\n",
    True: b"6\n6\n6\n6\n6\n2\n2\n2\n4\n1\n8\n",
}

SLICE_GUARDED = """\
slice_tail(a []uint, i uint, take bool) uint req i <= a.len:
 if take:
  a[..i]
  return 0
 return 1

main() uint:
 a = [1, 2, 3]
 slice_tail(a, 3, true)
"""

SLICE_CONTROL = """\
slice_tail(a []uint, i uint, take bool) uint:
 if take:
  a[..i]
  return 0
 return 1

main() uint:
 a = [1, 2, 3]
 i = a.len + 1
 slice_tail(a, i, true)
"""


def invoke(*command, work, settings, status=0):
    completed = subprocess.run(command, cwd=work, env=settings, capture_output=True, timeout=30)
    if completed.returncode != status or completed.stderr:
        raise ValueError(f"{command} returned {completed.returncode}\n{completed.stdout!r}\n{completed.stderr!r}")
    return completed.stdout


def check_report(qq, source, work, settings):
    report = json.loads(invoke(qq, "verify", "--json", "--no-tests", source, work=work, settings=settings),
                        object_pairs_hook=unique_fields)
    markers = {
        "retain": ("bounds", "unknown", 1),
        "prove": ("bounds", "proved", 1),
        "prove twice": ("bounds", "proved", 2),
        "inv prove": ("inv", "proved", 1),
    }
    expected = Counter()
    for line, text in enumerate(SOURCE.splitlines(), 1):
        if marker := text.partition(" // ")[2]:
            kind, status, count = markers[marker]
            expected[line, kind, status] = count
    annotated = {(line, kind) for line, kind, _ in expected if kind != "bounds"}
    actual = Counter((row["line"], row["kind"], row["status"]) for row in report["obligations"]
                     if Path(row["file"]) == source and
                     (row["kind"] == "bounds" or (row["line"], row["kind"]) in annotated))
    if actual != expected or report["disproved"] or report["assumed"]:
        raise ValueError(f"Unexpected loop obligations {dict(actual - expected)}, missing {dict(expected - actual)}")
    return sum(actual.values())


def check_slices(qq, work, settings, guarded, control):
    def report(source, command, *flags, status=0):
        raw = invoke(qq, command, "--json", *flags, source, work=work, settings=settings, status=status)
        return json.loads(raw, object_pairs_hook=unique_fields)

    for source, expected in ((guarded, "proved"), (control, "disproved")):
        status = int(expected == "disproved")
        result = report(source, "verify", status=status)
        rows = [(r["fn"], r["line"], r["status"]) for r in result.get("obligations", [])
                if r["kind"] == "bounds"]
        safety = report(source, "safety", status=status)
        if (rows != [("slice_tail", 3, expected)] or safety["ok"] is not (status == 0)
                or safety["disproved"] != status or safety["proved"] != result["proved"]):
            raise ValueError(f"Unexpected slice reports {result} {safety}")

    dynamic = work / "suffix.qq"
    dynamic.write_text("suffix(a const []uint, start uint) uint:\n a[..][start..].len\n", encoding="utf-8")
    result = report(dynamic, "verify")
    rows = [(r["kind"], r["line"], r["status"]) for r in result.get("obligations", [])]
    if rows != [("bounds", 2, "unknown")] or result["unknown"] != 1 or result["elidable"]:
        raise ValueError(f"Only the explicit endpoint needs a bounds check {result}")
    policy = "--require-proved"
    safety = report(dynamic, "safety", policy, status=1)
    at = dynamic.read_bytes().index(b"start..")
    site = dict(file=str(dynamic), line=2, column=8, span=[at, at + len("start")], kind="bounds")
    if (safety["ok"] is not False or safety["policy_failures"] != [policy]
            or safety["root_unresolved_obligations"] != 1 or safety["root_unresolved_locations"] != [site]):
        raise ValueError(f"Expected an unresolved slice at the lower endpoint {safety}")

    limits = work / "limits.qq"
    limits.write_text("""end(a str) uint: a[a.len..a.len].len
reversed(a str) uint: a[3..2].len
negative(a str) uint:
 i int=-1
 a[i..].len
""", encoding="utf-8")
    result = report(limits, "verify", status=1)
    rows = sorted((r["fn"], r["status"]) for r in result["obligations"] if r["kind"] == "bounds")
    if rows != [("end", "proved"), ("negative", "disproved"), ("reversed", "disproved")]:
        raise ValueError(f"Unexpected endpoint ordering or sign checks {result}")


def check_runtime(qq, source, work, settings):
    probe = build_probe(qq, ROOT, work, settings, direct=True)
    guarded = work / "slice_guarded.qq"
    control = work / "slice_control.qq"
    guarded.write_text(SLICE_GUARDED, encoding="utf-8")
    control.write_text(SLICE_CONTROL, encoding="utf-8")
    check_slices(qq, work, settings, guarded, control)
    guarded_proof = build_receipt(qq, probe, "x86_64-linux", guarded,
                                  work / "slice_guarded", settings)
    control_proof = build_receipt(qq, probe, "x86_64-linux", control,
                                  work / "slice_control", settings)
    if (guarded_proof["bounds_proved"], guarded_proof["bounds_retained"]) != (1, 0):
        raise ValueError(f"checked slice was not elided {guarded_proof}")
    if (control_proof["bounds_proved"], control_proof["bounds_retained"]) != (0, 1):
        raise ValueError(f"unchecked slice lost its retained check {control_proof}")
    output = work / "loop-effects"
    for release, expected in EXPECTED.items():
        proof = build_receipt(qq, probe, "x86_64-linux", source, output, settings, release=release, cwd=work)
        if not (proof["bounds_proved"] and proof["bounds_retained"]):
            raise ValueError(f"Both bounds dispositions must reach the receipt in release={release}")
        stdout = invoke(output, work=work, settings=settings)
        if stdout != expected:
            raise ValueError(f"Incorrect in-bounds loop output in release={release}: {stdout!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    qq = parser.parse_args().qq.resolve()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-verify-loop-effects-") as temporary:
        work = Path(temporary).resolve()
        source = work / "loop_effects.qq"
        source.write_text(SOURCE, encoding="utf-8")
        count = check_report(qq, source, work, settings)
        check_runtime(qq, source, work, settings)
    print(f"PASS {count} loop obligations, slice reports and two verified execution profiles")


if __name__ == "__main__":
    main()
