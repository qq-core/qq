#!/usr/bin/env python3
"""Check Box ownership transfer and borrowed payloads in default and cutover modes."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from cases import Case
from cases.cleanup_alias import CASES as CLEANUP_CASES
from cases.view_coerce import CASES as VIEW_CASES
from safety_cfg_cutover import ROOT, check_expectation, signature
from scfg_cutover_report import GateError, check_fixture_paths, check_report
from scfg_test_args import parse_compilers


def container_cleanup():
    containers = (
        ("vec", "vec", "vec.new<Item>()", "push(Item{&owner})"),
        ("deque", "collections", "collections.deque_new<Item>()", "push_back(Item{&owner})"),
        ("map", "map", "map.new<uint,Item>()", "set(1,Item{&owner})"),
        ("owned", "owned_map", "owned_map.new<Item>()", 'set("key",Item{&owner})'),
        ("nested", "vec", "vec.new<Wrapper>()", "push(Wrapper{Item{&owner}})"),
    )
    for name, module, constructor, insert in containers:
        for effect, action in (("close", "loan.close()"), ("read", "_=loan.amount")):
            closes = effect == "close"
            yield Case(f"container_{name}_{effect}", "temporal", "check", "err:E123" if closes else "pass", f"""
import std/{module}
struct Owner: amount uint
Owner.close(): amount=0
struct Item: loan *Owner
Item.close(): {action}
struct Wrapper: item Item
main() int uses alloc:
 owner=Owner{{100}}
 items={constructor}
 items.{insert}
 items.close()
 return owner.amount as int
""", must_contain=("borrowed owner 'owner'",) if closes else ())


def cases():
    yield from container_cleanup()
    for name, call in (("take", "take()"), ("replace", 'replace(str.buf_from("new"))')):
        yield Case("box_" + name, "temporal", "check", "pass", f"""import std/box
import std/str
extract(b *box.Box<str.Buf>) str.Buf uses alloc:
 out=b.{call}
 b.close()
 out
""")
    by_name = {case.name: case for case in (*VIEW_CASES, *CLEANUP_CASES)}
    for name in (
        "box_str_ret_e122",
        "box_take_str_ret_e122",
        "box_str_inval_e130",
        "box_take_str_inval_e130",
        "box_replace_str_inval_e130",
        "box_ref_after_take_e130",
        "drop_box_nested_reader",
        "drop_box_nested_close",
    ):
        yield by_name[name]


def check(binary, case, path, cutover):
    command = [binary, "check", "--json", "--no-cache"]
    if cutover:
        command.append("--safety-cfg-cutover")
    process = subprocess.run([*command, path], cwd=path.parent, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
                             text=True, capture_output=True, timeout=30)
    data = json.loads(process.stdout)
    status = process.returncode
    if cutover:
        rows = check_report(data, status, require_solver_work=True)
    else:
        errors = data.get("errors", [])
        if status != int(bool(errors)) or data.get("ok") is not (status == 0):
            raise GateError("default check exit status disagrees with report")
        rows = []
        for group, level in (("errors", "error"), ("warnings", "warning")):
            for row in data.get(group, []):
                if row.setdefault("level", level) != level:
                    raise GateError(f"unexpected diagnostic level in {group}")
                rows.append(row)
    check_fixture_paths(rows, path, path.parent)
    check_expectation(case, rows, status)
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
            # The two checkers can attribute a borrow to different source locations.
            for mode in ("default", "cutover"):
                reports = []
                for label, binary in binaries:
                    total += 1
                    try:
                        reports.append(check(binary, case, path, mode == "cutover"))
                    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
                        print(f"FAIL {label} {mode} {case.name} {error}")
                        failures += 1
                if len(reports) == 2 and reports[0] != reports[1]:
                    print(f"FAIL {mode} {case.name} paired diagnostic mismatch")
                    failures += 1
    print(f"Box transfer ran {total} checks with {failures} failures")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
