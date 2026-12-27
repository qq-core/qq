#!/usr/bin/env python3
"""Check owning return casts and nearby cleanup boundaries."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from safety_cfg_cutover import ROOT, GateError, check_report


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
    parser.add_argument("--stage0", type=Path, required=True)
    parser.add_argument("--selfhost", type=Path, required=True)
    args = parser.parse_args()
    binaries = (args.stage0.resolve(), args.selfhost.resolve())
    if os.path.samefile(*binaries):
        parser.error("Stage 0 and Selfhost must be distinct executables")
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
    print(f"Cast ownership passed {total - failures}/{total} paired cases")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
