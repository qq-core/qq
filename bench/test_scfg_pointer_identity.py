#!/usr/bin/env python3
"""Check pointer copies remain live across vector mutation and slot rebinding."""
import argparse
from pathlib import Path
import tempfile

from cases import Case
from safety_cfg_cutover import ROOT, invoke, signature
from scfg_cutover_report import GateError, function_coverage

HEADER = """import std/vec
struct Outer: v *Vec<uint>
"""

DESCRIPTOR = """struct Backing: data uint[2]
Backing.close(): data = [0, 0]
Backing.view() []uint: data[:]
struct Slot: value []uint
Slot.addr() *[]uint: &value
Slot.view() []uint: value
"""

CASES = (
    ("returned-descriptor-slot", DESCRIPTOR + """f() uint:
 b = Backing{[1, 2]}
 s = Slot{b.view()}
 *s.addr() = s.view()
 s.view()[0]
""", [], 5),
    ("returned-descriptor-payload", DESCRIPTOR + """f() uint:
 b = Backing{[1, 2]}
 s = Slot{[]}
 *s.addr() = b.view()
 b.close()
 s.view()[0]
""", [("E130", (14, 2), (13, 2), (12, 14))], 5),
    ("returned-descriptor-escape", """struct Slot: value []uint
Slot.addr() *[]uint: &value
f() *[]uint:
 s = Slot{[]}
 s.addr()
""", [("E122", (5, 1), (5, 1), (7, 2))], 2),
    ("pointer-header", """read(o *Outer) uint uses alloc mem:
 p=o.v
 o.v.push(1)
 p.len
""", [], 1),
    ("backing-view", """read(o *Outer) uint uses alloc mem:
 p=o.v.as_slice()
 o.v.push(1)
 p.len
""", [("E130", (6, 2), (5, 2), (4, 4))], 1),
    ("pointer-copies-and-backing-view", """read(o *Outer) uint uses alloc mem:
 p=o.v
 q=o.v
 s=o.v.as_slice()
 o.v.push(1)
 a=p.len+q.len
 a+s.len
""", [("E130", (9, 4), (7, 2), (6, 4))], 1),
    ("pointer-slot-rebind", """read(o *Outer,next *Vec<uint>) uint:
 p=o.v
 o.v=next
 p.len
""", [], 1),
    ("backing-view-after-slot-rebind", """read(o *Outer,next *Vec<uint>) uint uses alloc mem:
 p=o.v
 o.v=next
 s=p.as_slice()
 p.push(9)
 s.len
""", [("E130", (8, 2), (7, 2), (4, 4))], 1),
    ("two-pointer-copies", """read(o *Outer) uint uses alloc mem:
 p=o.v
 q=o.v
 o.v.push(1)
 p.len+q.len
""", [], 1),
    ("two-pointer-slot-rebind", """read(o *Outer,next *Vec<uint>) uint:
 p=o.v
 q=o.v
 o.v=next
 p.len+q.len
""", [], 1),
    ("indexed-copy-after-sibling-rebind", """struct Slot: key str, value,hash uint
struct Table: ents *Slot
Table.fill(i uint,k str,other *Slot) uses mem:
 e=ents
 q=other; q=ents; _=q
 ents[i].key=k
 e[i].hash=7
""", [], 1),
    ("indexed-two-live-copies", """struct Slot: key str, value,hash uint
struct Table: ents *Slot
Table.fill(i uint,k str) uint uses mem:
 e=ents; f=ents
 ents[i].key=k
 e[i].hash+f[i].value
""", [], 1),
    ("indexed-copies-and-element-address", """struct Slot: key str, value uint
struct Table: ents *Slot
Table.update(i uint,k str) uint uses mem:
 a=ents as *uint
 b=ents
 entry=&ents[i]
 ents[i].key=k
 n=a[0]+b[i].value
 n+entry.key.len
""", [("E130", (11, 4), (9, 2), (8, 8))], 1),
    ("backing-close", """read(o *Outer) uint uses alloc mem:
 p=o.v.as_slice()
 o.v.close()
 p.len
""", [("E130", (6, 2), (5, 2), (4, 4))], 1),
)


def check(binary, case, path, expected, functions):
    rows, marker, status = invoke(binary, case, path, path.parent, ROOT, ("--no-cache",), 60,
                                  require_solver_work=True)
    if not marker["frontend_ok"]:
        raise GateError(f"frontend rejected fixture {rows}")
    coverage = function_coverage(marker, path, path.parent)[path]
    if coverage != (functions, 0, functions):
        raise GateError(f"fixture coverage {coverage} expected {functions} checked functions")

    def pos(span):
        if span and (path.parent / span["file"]).resolve() == path:
            return span["line"], span["col"]
        return None

    actual = [(row["code"], pos(row), pos(row.get("mutation")), pos(row.get("binding"))) for row in rows]
    if status != int(bool(expected)) or actual != expected:
        raise GateError(f"got exit {status} and {actual}, expected {expected}")
    return signature(rows, path.parent)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    pair = args.stage0.resolve(), args.selfhost.resolve()
    if pair[0].samefile(pair[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    passed = 0
    with tempfile.TemporaryDirectory(prefix="scfg_pointer_identity_") as folder:
        root = Path(folder)
        for name, body, expected, functions in CASES:
            code = f"err:{expected[0][0]}" if expected else "pass"
            case = Case(name, "temporal", "check", code, HEADER + body)
            path = root / case.src_rel
            path.write_text(case.code, encoding="utf-8")
            results = []
            for binary in pair:
                try:
                    results.append(check(binary, case, path, expected, functions))
                except GateError as error:
                    print(f"FAIL {name} {binary.name} {error}")
            if len(results) == 2:
                if results[0] == results[1]:
                    passed += 1
                else:
                    print(f"FAIL {name} compiler diagnostics differ {results}")
    print(f"Pointer identity passed {passed}/{len(CASES)} paired cases")
    return int(passed != len(CASES))


if __name__ == "__main__":
    raise SystemExit(main())
