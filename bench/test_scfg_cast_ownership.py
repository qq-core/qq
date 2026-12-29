#!/usr/bin/env python3
"""Check owning return casts and nearby cleanup boundaries."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from safety_cfg_cutover import ROOT, GateError, check_report
from scfg_test_args import parse_compilers


def cases():
    owner = """mut g=0
struct Temp: n uint
Temp.close() uses state: g+=1
make() Temp: Temp{1}
"""
    defer = " p=&g\n defer: _=*p\n"
    returning = owner + "f() Temp uses state:\n" + defer
    yield "identity_return", returning + " make() as Temp\n", [], []
    yield "optional_return", owner + "f() ?Temp uses state:\n" + defer + " return make() as ?Temp\n", [], []
    branch = owner + "f(ok bool) Temp uses state:\n" + defer
    yield "nested_return", branch + " if ok: return (make() as Temp) as Temp\n Temp{2}\n", [], []

    row = "struct Row: n uint\nRow.close(): n=0\n"
    named = row + "read(o ?Row) ?uint: "
    for name, expr, cols in (
        ("optional_place", "o?.n+o?.n", (21, 26)),
        ("optional_cast", "(o as ?Row)?.n", (21,)),
        ("optional_address", "(&o?).n", (23,)),
    ):
        sites = [("E123", 3, col) for col in cols]
        yield name, named + expr + "\n", sites, sites
    yield "optional_transfer", named.rstrip() + "\n o?\n r=o?\n r.n\n", [], []
    yield "optional_value", row + "read() ?uint: (Row{7} as ?Row)?.n\n", [], []
    yield "fallible_value", row + "make() Row!bad: Row{7}\nread() uint!bad: make()?.n\n", [], []

    for name, expr, sites in (
        ("optional_guard", "\n if r=(o? as ?Row): return r.n\n 1", [(4, 8)]),
        ("optional_dead", "\n if false: return o?.n\n 1", [(4, 19)]),
        ("optional_presence", " ((o? as ?Row) != none) as uint", []),
        ("optional_query", " sizeof(o?.n)+alignof(o?)", []),
    ):
        errors = [("E123", line, col) for line, col in sites]
        yield name, named.rstrip() + expr + "\n", errors, errors
    array = row + "f(o ?Row[2]) ?uint: "
    site = [("E123", 3, 22)]
    yield "optional_slice", array + "(o?)[..1].len\n", site, site
    yield "optional_index", array + "(o?)[0].n\n", site, site
    yield "optional_argument", row + "v(a const []Row) uint: a.len\nf(o ?Row[2]) ?uint: v(o?)\n", [], []
    yield "optional_payload", row + "enum Wrap: some(Row), empty\nf(o ?Row) ?Wrap: Wrap.some(o?)\n", [], []
    method = row + "Row.val() uint: n\nf(o ?Row,b bool) ?uint: (if b: o? else: Row{0})"
    site = [("E123", 4, 32)]
    yield "optional_branch_field", method + ".n\n", site, site
    yield "optional_branch_receiver", method + ".val()\n", [], []
    site = [("E123", 4, 18)] * 2
    yield "optional_chain", row + "struct Box: slot ?Row\nf(b ?Box) ?uint: b?.slot?.n\n", site, site
    buf = "import std/str\nf(o ?str.Buf) ?bool uses alloc: "
    for name, expr, col in (
        ("optional_compare", 'o?=="x"', 33),
        ("optional_membership", '"x" in "y",o?,"z"', 44),
        ("optional_format", 'f"{o?}".len>0', 36),
    ):
        site = [("E123", 2, col)]
        yield name, buf + expr + "\n", site, site

    nested = [("E123", 3, 18), ("E123", 3, 19)]
    yield "optional_nested", row + "f(o ?Row) ?uint: (o? as ?Row)?.n\n", nested, nested
    enum = row + "enum V: one(Row), zero\nf(o ?V) ?uint: "
    arms = " {one(r): r.n zero: 0}\n"
    yield "optional_match_move", enum + "match o?" + arms, [], []
    for name, prefix, col in (("optional_match_cast", "match ", 23), ("optional_inner_match", "1+match ", 25)):
        site = [("E123", 4, col)]
        yield name, enum + prefix + "(o? as V)" + arms, site, site
    yield "optional_return_view", "import std/str\nf(o ?str.Buf) ?str uses alloc: o?\n", [("E122", 2, 32)], [("E122", 2, 1)]
    site = [("E123", 3, 11)]
    yield "optional_iter", "import std/vec\nf(o ?vec.Vec<uint>) ?uint uses alloc:\n for x in o?: return x\n 0\n", site, site

    stale = [("E130", 7, 12)]
    yield "discarded_optional", returning.replace("f() Temp", "f()") + " _=(make() as ?Temp) ?? Temp{2}\n", stale, stale
    yield "discarded_in_arm", branch + " if ok:\n  _=(make() as Temp).n\n  Temp{2}\n else: Temp{3}\n", stale, stale
    gate = "gate(ok bool) uint!stop { ok else stop; 0 }\n"
    later = [("E130", 9, 12)]
    arg = owner + gate + "relay(x Temp,n uint) Temp: x\nf(ok bool) Temp!stop uses state:\n" + defer
    yield "later_argument_failure", arg + " relay(make() as Temp,gate(ok)?) as Temp\n", later, later
    field = owner + gate + "struct Pair: x Temp, n uint\nf(ok bool) Pair!stop uses state:\n" + defer
    yield "later_initializer_failure", field + " Pair{make() as Temp gate(ok)?}\n", later, later

    moved = [("E123", 8, 4)]
    yield "named_transfer", """struct Temp: n uint
Temp.close(): n+=1
make() Temp: Temp{1}
consume(x Temp): x.close()
f():
 x=make()
 consume(x as Temp)
 _=x.n
""", moved, moved
    yield "borrow_through_cast", """import std/str
f() str uses alloc:
 (str.buf_from("x") as str.Buf) as str
""", [("E122", 3, 3)], [("E122", 2, 1)]


def check(binary, path, cutover):
    command = [binary, "check", "--json", "--no-cache"]
    if cutover:
        command.append("--safety-cfg-cutover")
    process = subprocess.run([*command, path], cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
                             text=True, capture_output=True, timeout=60)
    data = json.loads(process.stdout)
    if cutover:
        rows = check_report(data, process.returncode, require_solver_work=True)
    else:
        rows = data.get("errors", []) + data.get("warnings", [])
        if process.returncode != int(bool(data.get("errors"))) or data.get("ok") != (process.returncode == 0):
            raise GateError("ordinary check exit status disagrees with report")
    sites = []
    for row in rows:
        if (ROOT / row["file"]).resolve() != path or row.get("level", "error") != "error":
            raise GateError(f"unexpected diagnostic {row}")
        sites.append((row["code"], row["line"], row["col"]))
    return sorted(sites)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    binaries, mode = parse_compilers(parser)
    (ROOT / "target").mkdir(exist_ok=True)
    total = failures = 0
    with tempfile.TemporaryDirectory(prefix="scfg_cast_", dir=ROOT / "target") as folder:
        for name, source, ordinary, cutover in cases():
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            total += 1
            try:
                actual = [check(binary, path, enabled) for binary in binaries for enabled in (False, True)]
            except (GateError, OSError, ValueError, subprocess.TimeoutExpired) as error:
                print("FAIL", name, error)
                failures += 1
                continue
            expected = [ordinary, cutover] * len(binaries)
            if actual != expected:
                print("FAIL", name, "expected", expected, "actual", actual)
                failures += 1
    print(f"Cast ownership passed {total - failures}/{total} {mode} cases")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
