#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check which bounds proofs survive effects in loop invariants and operands."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import unique_fields
from direct_linux import ROOT, host_target
from verify_receipts import build_probe, build_receipt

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

// A right operand may change a local after the left operand has read it.
assigned(a const []uint,i uint,take bool) uint:
 j=i & (if take {i=0;15} else {7})
 if i>=a.len: return 0
 a[j] // retain

indexed(a const []uint,i uint,take bool) uint:
 if a.len==0: return 0
 a[i-(((if take {i=a.len;0} else {i=a.len;1}) & 0)+1)] // retain

sliced(a const []uint,take bool) uint:
 if a.len<2: return 0
 i=if take: 1 else: 2
 b=a[..i + ((if take {i=2;5} else {i=2;7}) & 0)] // prove
 b[1] // retain

ranged(a const []uint,i uint,take bool) uint:
 n=0
 for j..(i & (if take {i=0;15} else {7})):
  if i>=a.len: return 0
  n+=a[j] // retain
 n

// Assigning the result changes which value a repeated operand read would see.
quotient(a const []uint,i uint) uint:
 if a.len<4||i==0||i>2: return 0
 i=a.len/i // div prove
 a[i] // retain

guarded(a const []uint,i uint) uint:
 if a.len<4||i<2: return 0
 i=a.len/i // div prove
 a[i] // prove

distance(a const []uint,i uint) uint:
 if a.len!=3: return 0
 i=a.len-((i>>1) & 1)
 a[i] // retain

// The slice length belongs to the view captured before the index runs.
prefix(a const []uint,n uint,take bool) uint:
 if n>a.len: return 0
 a[..n][if take {n=2;1} else {n=3;0}] // prove and retain

fixed(a const []uint,take bool) uint:
 if a.len!=3: return 0
 n=2
 a[..n][if take {n=0;1} else {n=1;0}] // prove twice

// Compare the saved left value with the right value after its effects.
compared(a const []uint,i uint,take bool) uint:
 if a.len==0: return 0
 same=i==(if take {i=0;a} else {i=1;a})[..i].len // prove
 n=if same: 0 else: a.len
 a[n] // retain

unchanged(a const []uint,i uint) uint:
 if a.len==0||i>a.len: return 0
 n=if i==a[..i].len: 0 else: a.len // prove
 a[n] // prove

logical(a const []uint,b,take bool) uint:
 if a.len==0: return 0
 same=b==((if take {b=false;true} else {b=true;true})&&b)
 n=if same: 0 else: a.len
 a[n] // retain

// The endpoint still has a nonzero range after the base updates it.
known_prefix(a const []uint,take bool) uint:
 if a.len<2: return 0
 i=0
 b=(if take {i=1;a} else {i=2;a})[..i] // retain
 b[0] // prove

mixed(mask uint) uint: mask^(mask>>2)

stable(a const []uint,i uint,mask uint) uint:
 if i>=a.len: return 0
 j=mixed(mask) & i
 n=a[j] // prove
 j=(j+1) & i
 n+=a[j] // prove
 for k..(i & mask):
  n+=a[k] // prove
 n+a[a.len-1] // prove

windows(a const []uint) uint:
 i=0
 total=0
 while a.len-i>=2:
  total+=a[i+1] // prove
  i++
 total

wrapped(a const []uint) uint:
 i=0
 total=0
 while 0<a.len-(i+2):
  total+=a[i] // retain
  i++
 total

skipped(a const []uint,skip bool) uint:
 i=0
 total=0
 while 1<a.len-i:
  total+=a[i+1] // retain
  if skip:
   i+=3
   continue
  i++
 total

main() uint uses io mem:
 data uint[2]=[2,5]
 if args_len()>1:
  check=args_len()>2
  i=if check: 3 else: 1
  more uint[4]=[2,5,7,9]
  d=if check: 1 else: 2
  result=match arg(1):
   "assigned": assigned(data[..],i,true)
   "indexed": indexed(data[..],i,true)
   "sliced": sliced(data[..],check)
   "ranged": ranged(data[..],i,true)
   "quotient": quotient(more[..],d)
   "distance": distance(more[..3],d) // prove
   "prefix": prefix(data[..],d,true)
   "compared": compared(data[..],check as uint,true)
   "logical": logical(data[..],check,true)
   "skipped": skipped(data[..],check)
   "wrapped": wrapped(more[..d]) // prove
   _: return 1
  print_u(result)
  return 0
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
 print_u(windows(data[..]))
 0
"""
# Development evaluates invariants. Release leaves each cursor at zero.
EXPECTED = {
    False: b"12\n12\n12\n12\n12\n5\n2\n2\n4\n1\n8\n5\n",
    True: b"6\n6\n6\n6\n6\n2\n2\n2\n4\n1\n8\n5\n",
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
        "div prove": ("div", "proved", 1),
        "inv prove": ("inv", "proved", 1),
    }
    expected = Counter()
    for line, text in enumerate(SOURCE.splitlines(), 1):
        if annotation := text.partition(" // ")[2]:
            for marker in annotation.split(" and "):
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
    target = host_target()
    if target is None:
        raise RuntimeError("loop checks require a supported Linux host")
    probe = build_probe(qq, ROOT, work, settings, direct=True, target=target)
    guarded = work / "slice_guarded.qq"
    control = work / "slice_control.qq"
    guarded.write_text(SLICE_GUARDED, encoding="utf-8")
    control.write_text(SLICE_CONTROL, encoding="utf-8")
    check_slices(qq, work, settings, guarded, control)
    guarded_proof = build_receipt(qq, probe, target, guarded,
                                  work / "slice_guarded", settings)
    control_proof = build_receipt(qq, probe, target, control,
                                  work / "slice_control", settings)
    if (guarded_proof["bounds_proved"], guarded_proof["bounds_retained"]) != (1, 0):
        raise ValueError(f"checked slice was not elided {guarded_proof}")
    if (control_proof["bounds_proved"], control_proof["bounds_retained"]) != (0, 1):
        raise ValueError(f"unchecked slice lost its retained check {control_proof}")
    output = work / "loop-effects"
    for release, expected in EXPECTED.items():
        proof = build_receipt(qq, probe, target, source, output, settings, release=release, cwd=work)
        if not (proof["bounds_proved"] and proof["bounds_retained"]):
            raise ValueError(f"Both bounds dispositions must reach the receipt in release={release}")
        stdout = invoke(output, work=work, settings=settings)
        if stdout != expected:
            raise ValueError(f"Incorrect in-bounds loop output in release={release}: {stdout!r}")
        for mode, value in (("assigned", 5), ("indexed", 2), ("sliced", 5), ("ranged", 2),
                            ("quotient", 7), ("distance", 7), ("prefix", 5),
                            ("compared", 2), ("logical", 2), ("skipped", 5), ("wrapped", 0)):
            if invoke(output, mode, work=work, settings=settings) != f"{value}\n".encode():
                raise ValueError(f"Incorrect {mode} result in release={release}")
            stop = subprocess.run([output, mode, "check"], cwd=work, env=settings, capture_output=True, timeout=10)
            if stop.returncode != 1 or stop.stdout or not stop.stderr.startswith(b"qq trap 0x05"):
                raise ValueError(f"Expected a bounds check for {mode} in release={release}, got {stop}")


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
    print(f"PASS {count} loop and operand obligations, slice reports and two verified execution profiles")


if __name__ == "__main__":
    main()
