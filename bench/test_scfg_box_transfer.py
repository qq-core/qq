#!/usr/bin/env python3
"""Check Box ownership transfer and borrowed payloads in both solvers."""
import argparse
from pathlib import Path
import tempfile

from cases import Case
from cases.view_coerce import CASES as VIEW_CASES
from safety_cfg_cutover import GateError, ROOT, check_expectation, invoke, signature
from scfg_test_args import parse_compilers


def cases():
    for name, call in (("take", "take()"), ("replace", 'replace(str.buf_from("new"))')):
        yield Case("box_" + name, "temporal", "check", "pass", f"""import std/box
import std/str
extract(b *box.Box<str.Buf>) str.Buf uses alloc:
 out=b.{call}
 b.close()
 out
""")
    by_name = {case.name: case for case in VIEW_CASES}
    for name in (
        "box_str_ret_e122",
        "box_str_inval_e130",
        "box_ref_after_take_e130",
    ):
        yield by_name[name]


def check(binary, case, path):
    rows, _, status = invoke(binary, case, path, path.parent, ROOT, ("--no-cache",), 30,
                             require_solver_work=True)
    check_expectation(case, rows, status)
    if case.expected != "pass":
        if not rows or any((path.parent / row["file"]).resolve() != path for row in rows):
            raise GateError("expected the diagnostic in the Box fixture")
    return signature(rows, path.parent)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    compilers, _ = parse_compilers(parser)
    binaries = tuple(zip(("Stage 0", "Selfhost")[-len(compilers):], compilers, strict=True))
    failures = 0
    total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_box_") as directory:
        fixture_root = Path(directory).resolve()
        for case in cases():
            path = fixture_root / case.src_rel
            path.write_text(case.code, encoding="utf-8")
            reports = []
            for label, binary in binaries:
                total += 1
                try:
                    reports.append(check(binary, case, path))
                except GateError as error:
                    print(f"FAIL {label} {case.name} {error}")
                    failures += 1
            if len(reports) == 2 and reports[0] != reports[1]:
                print(f"FAIL {case.name} paired diagnostic mismatch")
                failures += 1
    print(f"Box cutover ran {total} checks with {failures} failures")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
