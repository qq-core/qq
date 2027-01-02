#!/usr/bin/env python3
"""Check that E130 names only the view and owner supported by the solved operations."""
import argparse
from pathlib import Path
import tempfile

from cases import Case, build_cases
from safety_cfg_cutover import ROOT, invoke


REPAIR = ". Use the view before the mutation or borrow again afterward if the owner is still live."
GENERIC = "use of view invalidated by owner mutation"
EXPECTED = {
    "indexed_text_str_mutation": ("use of 'p' invalidated by mutation of 'b'", ((10, 10), (8, 4), (9, 2))),
    "indexed_text_bytes_mutation": ("use of 'p' invalidated by mutation of 'b'", ((11, 10), (9, 4), (10, 2))),
    "ownership_callback_result_alias_mutate_b": (
        "use of 'view' invalidated by mutation of 'b'", ((12, 2), (8, 4), (11, 2)),
    ),
    "indirect_arena_closure": (
        "use of view invalidated by mutation of 'pool'", ((11, 2), (7, 4), (10, 2)),
    ),
    "ownership_callback_result_alias_mutate_a": None,
    "ownership_callback_stale_view": (GENERIC, ((12, 2), (9, 4), (11, 2))),
    "joined_receivers": (GENERIC, ((8, 2), (5, 7), (7, 2))),
    "copied_record": ("use of 's' invalidated by mutation of 'b'", ((8, 2), (5, 12), (7, 2))),
    "assigned_field": ("use of view invalidated by mutation of 'b'", ((8, 2), (6, 9), (7, 2))),
}
RECORD = """import std/str
struct Slot: text str
f() uint uses alloc:
 b=str.buf_from("x")
{}
 b.clear()
 s.text.len
"""
JOINED_RECEIVERS = """import std/str
run(choose bool) uint uses alloc:
 a=str.repeat("a",1)
 b=str.repeat("b",1)
 view=a.as_str()
 ptr=if choose: &a else: &b
 ptr.push("!")
 view.len
"""


def position(row, path):
    if (path.parent / row["file"]).resolve() != path:
        raise AssertionError((row, path))
    return row["line"], row["col"]


def check(binary, case, path):
    rows, report, status = invoke(
        binary, case, path, path.parent, ROOT, ("--no-cache",), 60, require_solver_work=True,
    )
    if not report["frontend_ok"]:
        raise AssertionError((case.name, binary, report))
    expected = EXPECTED[case.name]
    if expected is None:
        if status or rows:
            raise AssertionError((case.name, binary, status, rows))
        return rows
    if (status, len(rows)) != (1, 1):
        raise AssertionError((case.name, binary, status, rows))
    row, = rows
    message, sites = expected
    checked_sites = tuple(position(place, path) for place in (row, row["binding"], row["mutation"]))
    if checked_sites != sites:
        raise AssertionError((case.name, binary, checked_sites, sites))
    if (row["code"], row["msg"]) != ("E130", message + REPAIR):
        raise AssertionError((case.name, binary, row))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    binary = parser.parse_args().qq.resolve()
    cases = {case.name: case for case in build_cases() if case.name in EXPECTED}
    for name, source in (
        ("joined_receivers", JOINED_RECEIVERS),
        ("copied_record", RECORD.format(' orig=Slot{b.as_str()}\n s=orig')),
        ("assigned_field", RECORD.format(' s=Slot{"s"}\n s.text=b.as_str()')),
    ):
        cases[name] = Case(name, "temporal", "check", "err:E130", source)
    (ROOT / "target").mkdir(exist_ok=True)
    failures = 0
    with tempfile.TemporaryDirectory(prefix="scfg_named_view_", dir=ROOT / "target") as folder:
        for name in EXPECTED:
            case = cases[name]
            path = Path(folder) / (name + ".qq")
            path.write_text(case.code)
            try:
                check(binary, case, path)
            except (AssertionError, ValueError) as error:
                print("FAIL", error)
                failures += 1
    print(f"Named local views passed {len(cases) - failures}/{len(cases)} cases")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
