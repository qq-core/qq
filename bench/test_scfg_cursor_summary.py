#!/usr/bin/env python3
"""Check that local pointer steps keep the caller's loans alive."""
import argparse
from pathlib import Path
import tempfile

from safety_cfg_cutover import Case, GateError, ROOT, invoke, signature
from scfg_test_args import matching_results, parse_compilers


def cases():
    for name, param, step, result in (
        ("parameter", "const *byte", "p++", "p[0]"),
        ("alias", "*byte", "q=p; q--", "q[0]"),
        ("element", "*byte", "p[0]++", "p[0]"),
    ):
        start = int(name == "alias")
        source = f"""struct Owner: data byte[2]
Owner.close(): _=data.len
Owner.view() const *byte: &data[0]
step(p {param}) byte uses mem:
 {step}
 {result}
Owner.read() byte uses mem: step(&data[{start}])
main() int uses mem:
 use r=Owner{{[1,2]}}
 v=r.view()
 _=r.read()
 if *v==1: return 1
 0
"""
        yield name, source, [("E130", 12, 6)] if name == "element" else []
    yield "field", """struct Cursor: p *byte
Cursor.view() const *byte: p
Cursor.next() uses mem: p++
main() int uses mem:
 data byte[2]=[1,2]
 r=Cursor{&data[0]}
 v=r.view()
 r.next()
 if *v==1: return 1
 0
""", [("E130", 9, 6)]
    yield "decimal", """import std/str
struct Record: text str
Record.view() str: text
Record.number() ?int:
 str.parse_i64(text) !_: return none
main() int:
 r=Record{"12"}
 v=r.view()
 _=r.number()
 if v=="12": return 1
 0
""", []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    binaries, mode = parse_compilers(parser)
    (ROOT / "target").mkdir(exist_ok=True)
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_cursor_", dir=ROOT / "target") as folder:
        for name, source, expected in cases():
            total += 1
            case = Case(name, "temporal", "check", "err:E130" if expected else "pass", source)
            (Path(folder) / case.src_rel).write_text(source)
            try:
                reports = []
                for binary in binaries:
                    rows, _, _ = invoke(binary, case, case.src_rel, folder, ROOT, (), 30, require_solver_work=True)
                    if any(row["file"] != case.src_rel or row["level"] != "error" for row in rows):
                        raise GateError(f"{binary.name} reported diagnostics outside the expected fixture errors")
                    reports.append(rows)
                sites = [[(r["code"], r["line"], r["col"]) for r in report] for report in reports]
                if any(found != expected for found in sites):
                    raise GateError(f"compilers emitted {sites}, expected {expected}")
                if not matching_results([signature(rows, folder) for rows in reports]):
                    raise GateError("paired diagnostics differ")
                passed += 1
            except GateError as error:
                print("FAIL", name, error)
    print(f"Cursor summaries passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
