#!/usr/bin/env python3
"""Keep independent solver reports at the source sites that triggered them."""

import argparse
from pathlib import Path
import tempfile

from test_scfg_cutover_gate import ROOT, cases as gate_cases, check


def cases():
    yield "pointer_reads", "E130", """struct Raw: n uint
Raw.close(): n=0
Raw.ptr() *uint: &n
main() uint:
 r=Raw{n=3}
 p=r.ptr()
 r.close()
 (*p)+(*p)
""", [(8, 4), (8, 9)]
    yield "guard_payload", "E130", """struct Raw: n uint
Raw.close(): n=0
Raw.ptr() ?*uint: &n
Raw.view() *uint: &n
main() uint:
 r=Raw{n=3}
 v=r.ptr()
 other=r.view()
 r.close()
 if payload=v: return *payload+*other
 0
""", [(10, 13), (10, 33)]
    yield "thread_calls", "E134", """import std/os
import std/par

worker(_ os.ThreadBound) {}

main() uses alloc sync { use sc = par.scope(); sc.go(worker, os.ThreadBound{}) !_: {}; sc.go(worker, os.ThreadBound{}) !_: {} }
""", [(6, 48), (6, 88)]
    yield "thread_call_operand", "E134", """import std/cell
import std/par
struct Box: inner par.Shared<cell.Cell<uint>>

read(s par.Shared<cell.Cell<uint>>) uses alloc sync mem:
 b=par.shared(Box{inner=s})
 _=b.strong_count()
""", [(5, 1), (6, 15)]
    for name, expected, source in gate_cases():
        if name in ("closure_pointer_close", "interface_pointer_close", "returned_pointer_assign", "sibling_closures"):
            yield name, "E130", source, [(line, col) for code, line, col in expected if code == "E130"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if binaries[0].samefile(binaries[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_diagnostic_sites_", dir=ROOT / "target") as folder:
        for name, wanted_code, source, expected in cases():
            total += 1
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            results = [check(binary, path) for binary in binaries]
            sites = [sorted((line, col) for code, line, col in local.elements() if code == wanted_code)
                     for local, _, _ in results]
            if results[0] != results[1] or any(actual != expected for actual in sites):
                print(f"FAIL {name} {sites}, expected {expected}")
            else:
                passed += 1
    print(f"Diagnostic sites passed {passed}/{total} paired cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
