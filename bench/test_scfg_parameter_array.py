#!/usr/bin/env python3
"""Check call effects on fixed arrays and views of the same storage."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

from test_scfg_cutover_gate import ROOT, check


def cases():
    head = "struct Data: n uint\nstruct Env: kept *Data, values {ty}\n"
    write = "write(e *Env, i uint) uses mem: {lhs}\n"
    body = "read(e *Env, i uint) uint uses mem:\n saved={binding}\n {call}(e,i)\n {read}\n"
    for name, ty, lhs, binding, read, forward, stale in (
        ("constant", "uint[2]", "e.values[0]=9", "e.kept", "saved.n", False, False),
        ("forwarded", "uint[2]", "e.values[i]=9", "e.kept", "saved.n", True, False),
        ("compound", "uint[2]", "e.values[i]+=9", "e.kept", "saved.n", False, False),
        ("same_array", "uint[2]", "e.values[i]=9", "e.values[..]", "saved[0]", True, True),
        ("slice", "[]uint", "e.values[i]=9", "e.kept", "saved.n", False, True),
        ("array_pointer", "*uint[2]", "(*e.values)[i]=9", "e.kept", "saved.n", False, True),
    ):
        relay = "relay(e *Env, i uint) uses mem: write(e,i)\n" if forward else ""
        src = head.format(ty=ty) + write.format(lhs=lhs) + relay
        src += body.format(binding=binding, read=read, call="relay" if forward else "write")
        yield name, src, [("E130", len(src.splitlines()), 2)] if stale else []
    yield "nested_record", """struct Data: n uint
struct Section: values uint[2]
struct Env: kept *Data, section Section
write(e *Env, i uint) uses mem: e.section.values[i]=9
read(e *Env, i uint) uint uses mem:
 saved=e.kept
 write(e,i)
 saved.n
""", []
    yield "stored_alias", """struct Env: kept *uint, values uint[2]
write(e *Env, i uint) uses mem: e.values[i]=9
read() uint uses mem:
 e Env
 e.kept=&e.values[0]
 saved=e.kept
 write(&e,0)
 *saved
""", [("E130", 8, 3)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    pair = args.stage0.resolve(), args.selfhost.resolve()
    if pair[0].samefile(pair[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_parameter_array_", dir=ROOT / "target") as folder:
        for name, source, expected in cases():
            total += 1
            path = Path(folder) / (name + ".qq")
            path.write_text(source, encoding="utf-8")
            first, second = (check(binary, path) for binary in pair)
            if first != second or first[0] != Counter(expected) or first[1]:
                print(f"FAIL {name}", first[:2], second[:2], "expected", expected)
            else:
                passed += 1
    print(f"Parameter array effects passed {passed}/{total} paired cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
