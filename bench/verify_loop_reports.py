#!/usr/bin/env python3
"""Check that loop verification reports agree about retained checks."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import tempfile

from torture_output import run_cmd

ROOT = Path(__file__).resolve().parents[1]

LOOP_SOURCES = {
    "nested_unproved_inv_div_zero": """main() uint uses io:
 n = args_len() + 1
 i=1
 k=0
 sum=0
 while k < n inv i > 0:
  j=n - 1
  while j < n inv j > 0:
   if j + 1 == n: i=0
   sum += 10 / i
   j += 1
  k += 1
 sum
""",
    "range_continue_unproved_inv_oob": """main() uint uses io:
 arr uint[4] = [10, 20, 30, 40]
 s = arr[..]
 sum = 0
 n = args_len() + 8
 for i..n inv i < s.len:
  if i < s.len: continue
  sum += s[i]
 sum
""",
    "range_break_unproved_inv": """main() int uses io:
 arr uint[4] = [10, 20, 30, 40]
 s = arr[..]
 sum = 0
 n = args_len() + 8
 for i..n inv i < s.len:
  if i == 2: break
  sum += s[i]
 sum as int
""",
    "range_call_mutates_inv_divisor": """zero(p *uint) bool:
 *p = 0
 true
main() uint uses io:
 d = 1
 sum = 0
 n = args_len() + 2
 for i..n inv d > 0:
  if i == 0: continue
  _ = zero(&d)
  sum += 10 / d
 sum
""",
    "iteration_element_bounds": """main() uint:
 src byte[3] = [1, 0, 255]
 full uint[256]
 short uint[255]
 for value in src:
  full[value]++
  short[value]++
 full[255]
""",
    "checked_slice_width": """main() uint uses io:
 s="abcdefghijklm"
 p=args_len()
 n=args_len()+2
 same=s[p+2 .. n+(2+p)]
 different=s[p+2 .. p+1+n]
 total=0
 for i..n:
  total+=same[i] as uint
  total+=different[i] as uint
 total
""",
}

EXPECTED = {
    "nested_unproved_inv_div_zero": ((10, "div", "unknown"), (8, "inv", "unknown"), (6, "inv", "unknown")),
    "range_continue_unproved_inv_oob": ((8, "bounds", "unknown"), (6, "inv", "unknown")),
    "range_break_unproved_inv": ((8, "bounds", "unknown"), (6, "inv", "unknown")),
    "range_call_mutates_inv_divisor": ((11, "div", "unknown"), (8, "inv", "unknown")),
    "iteration_element_bounds": ((6, "bounds", "proved"), (7, "bounds", "unknown"), (8, "bounds", "proved")),
    "checked_slice_width": ((5, "bounds", "unknown"), (6, "bounds", "unknown"),
                            (9, "bounds", "proved"), (10, "bounds", "unknown")),
}


def check_break_scopes(run, directory: Path) -> None:
    stop = "(if d==0 { break; true } else { false })"
    lo = "(if d==0 { break; d } else { d })"
    items = '(if d==0 { break; "a" } else { "a" })'
    headers = {
        "while_condition": (f"while {stop}", "return 1"),
        "while_invariant": (f"while true inv {stop}", "return 1"),
        "range_start": (f"for i in {lo}..1", "return i+1"),
        "range_end": (f"for i..{lo}", "return i+1"),
        "range_filter": (f"for i..1 if {stop}", "return i+1"),
        "range_invariant": (f"for i..1 inv {stop}", "return i+1"),
        "iterable": (f"for item in {items}", "return 1+item as uint"),
        "iter_filter": (f'for item in "a" if {stop}', "return 1+item as uint"),
    }
    bodies = {"while_body": ("while true", "break"), "range_body": ("for _..1", "break")}
    path = directory / "break_scopes.qq"
    functions = "".join(
        f"{name}(d uint) uint:\n while d==0:\n  {header}:\n   {body}\n  return 2\n 42/d\n\n"
        for name, (header, body) in (headers | bodies).items()
    )
    functions += """for_relation(start, limit uint, take bool) uint:
 if start>=limit: return 1
 i=start
 if i>=limit: return 2
 for _..2:
  while (if take { i=limit; break; true } else { false }):
   return 3
  i=start
 assert(i<limit)
 i

for_bounds(values const []uint, start uint, take bool) uint:
 if start>=values.len: return 1
 i=start
 if i>=values.len: return 2
 for _..2:
  while (if take { i=values.len; break; true } else { false }):
   return 3
  i=start
 values[i]

main() uint: 0
"""
    path.write_text(functions, encoding="utf-8")
    rows = json.loads(run(path, "verify", "--json", "--no-tests"))["obligations"]
    expected = Counter((name, "div", "unknown") for name in headers)
    expected.update((name, "div", "proved") for name in bodies)
    expected.update((("for_relation", "assert", "unknown"), ("for_bounds", "bounds", "unknown")))
    found = Counter((o["fn"], o["kind"], o["status"]) for o in rows if o["kind"] != "inv")
    if found != expected:
        raise ValueError(f"Unexpected loop break scope checks {found - expected}, missing {expected - found}")


def check_loop_reports(qq: str, directory: Path) -> None:
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")

    def run(path, *args):
        rc, out, err, expired = run_cmd([qq, *args, str(path)], 20, directory, settings)
        if rc or err or expired:
            raise ValueError(f"{path.name} {args} exit {rc}, timed out={expired}\n{out}{err}")
        return out

    for name, source in LOOP_SOURCES.items():
        path = directory / f"adv_{name}.qq"
        path.write_text(source, encoding="utf-8")
        expected = Counter(EXPECTED[name])
        counts = Counter(status for _, _, status in EXPECTED[name])
        counts["elidable"] = counts["proved"]
        report = json.loads(run(path, "verify", "--json", "--no-tests"))
        rows = report["obligations"]
        seen = Counter((o["line"], o["kind"], o["status"]) for o in rows)
        keys = ("proved", "disproved", "unknown", "assumed", "elidable")
        if seen != expected or any(o["fn"] != "main" for o in rows) or any(report[k] != counts[k] for k in keys):
            raise ValueError(f"{name} unexpected verification obligations {report}")
        text_rows = Counter(
            f"[{o['status']}] {o['file']}:{o['line']} {o['fn']} {o['kind']}"
            + (f": {o['detail']}" if "detail" in o else "") for o in rows
        )
        summary = (f"verify: {counts['proved']} proved, {counts['disproved']} disproved, "
                   f"{counts['unknown']} unknown, {counts['assumed']} assumed "
                   f"({counts['elidable']} elidable) cert={report['cert'][:12]}")
        text = run(path, "verify", "--no-tests").splitlines()
        if Counter(text[:-1]) != text_rows or text[-1:] != [summary]:
            raise ValueError(f"{name} text and JSON verification reports disagree {text}")
        safety = json.loads(run(path, "safety", "--json"))
        if (safety["ok"] is not True or safety["unresolved_obligations"] != counts["unknown"]
                or any(safety[k] != counts[k] for k in ("proved", "disproved", "assumed"))):
            raise ValueError(f"{name} safety and verification reports disagree {safety}")


    check_break_scopes(run, directory)

    sdk = directory / "receiver"
    sdk.mkdir()
    (sdk / "vec.qq").write_text("""struct Vec<T>: ptr *T,len,cap uint
Vec<T>.stable(i uint) T {assert(i<len);self[i]}
Vec<T>.shorten(i uint) T {assert(i<len);for j..i {len--};self[i]}
""")
    settings["QQ_STD"] = str(sdk)
    path = directory / "receiver.qq"
    path.write_text("""import std/vec
main() uint uses io:
 a uint[4]
 v=trust {vec.Vec<uint>{a.ptr 2 4}}
 i=arg(1).len
 v.stable(i)+v.shorten(i)
""")
    rows = json.loads(run(path, "verify", "--json", "--no-tests"))["obligations"]
    states = {o["fn"].split(".")[-1]: o["status"] for o in rows if o["kind"] == "bounds"}
    if states != {"stable": "proved", "shorten": "unknown"}:
        raise ValueError(f"Unexpected receiver checks {states}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_verify_loops_") as td:
        check_loop_reports(str(args.qq.resolve()), Path(td))
    print(f"PASS {len(LOOP_SOURCES)} loop verification reports and nested break scope checks")


if __name__ == "__main__":
    main()
