#!/usr/bin/env python3
"""Check that library mode opens interface summaries even when main is present."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .scfg_cutover_report import GateError, check_report
    from .scfg_test_args import parse_compilers
else:
    from scfg_cutover_report import GateError, check_report
    from scfg_test_args import parse_compilers

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """import std/str
iface Worker:
 touch(p *str.Buf) uint
struct Reader: n uint
Reader.touch(p *str.Buf) uint: p.len + n
check(w Worker, p *str.Buf) uint:
 v = p.as_str()
 _ = w.touch(p)
 v.len
main() int: 0
"""
BOXED_SOURCE = """import std/str
iface Worker:
 touch(p *str.Buf) uint
struct Reader: n uint
Reader.touch(p *str.Buf) uint: p.len + n
check_boxed(p *str.Buf) uint:
 reader = Reader{1}
 v = p.as_str()
 _ = (&reader as Worker).touch(p)
 v.len
main() int: 0
"""


def run(binary, fixture, library, expect_e130):
    command = [str(binary), "check", "--json", "--safety-cfg-cutover"]
    if library:
        command.append("--library")
    command.append(str(fixture))
    process = subprocess.run(command, cwd=ROOT,
                             env=dict(os.environ, QQ_STD=str(ROOT / "std")),
                             capture_output=True, text=True, timeout=60)
    try:
        data = json.loads(process.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{binary} returned invalid JSON: {process.stderr}") from error
    check_report(data, process.returncode, require_solver_work=True)
    if not data["safety_cfg_cutover"]["frontend_ok"]:
        raise GateError(f"{binary} rejected the fixture before SCFG analysis")
    codes = [row["code"] for row in data.get("errors", [])
             if Path(row["file"]).resolve() == fixture.resolve()]
    expected = ["E130"] if expect_e130 else []
    if codes != expected:
        raise GateError(f"{binary} {fixture.name} produced {codes}, expected {expected}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    binaries, mode = parse_compilers(parser)
    with tempfile.TemporaryDirectory(prefix="scfg_library_") as folder:
        cases = (("dynamic_closed", SOURCE, False, False),
                 ("dynamic_library", SOURCE, True, True),
                 ("boxed_library", BOXED_SOURCE, True, False))
        for name, source, library, expect_e130 in cases:
            fixture = Path(folder) / f"{name}.qq"
            fixture.write_text(source, encoding="utf-8")
            for binary in binaries:
                run(binary, fixture, library, expect_e130)
    print(f"Library open world passed {len(cases)}/{len(cases)} {mode} cases")


if __name__ == "__main__":
    main()
