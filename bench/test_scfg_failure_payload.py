#!/usr/bin/env python3
"""Check exit operand effects and guard continuation provenance."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .scfg_cutover_report import GateError, check_report, fixture_errors
    from .scfg_test_args import parse_compilers
else:
    from scfg_cutover_report import GateError, check_report, fixture_errors
    from scfg_test_args import parse_compilers


MUTATION = """import std/str
grow(b *str.Buf) uint uses alloc:
 b.push("more")
 1
stop(b *str.Buf,ok bool) uint!bad(uint) uses alloc:
 {exit}
read(ok bool) uint uses alloc:
 a=str.buf_from("a")
 b=str.buf_from("b")
 v={owner}.as_str()
 x=stop(&b,ok) !bad(value): value
 v.len+x
"""

BINDING = """import std/str
choose(a,b const *str.Buf,ok bool) {result}:
 p=a
 ok else {exit}
 p.as_str()
read(ok bool) uint uses alloc:
 a=str.buf_from("a")
 b=str.buf_from("b")
 v=choose(&a,&b,ok){catch}
 b.push("more")
 v.len
"""


def cases():
    for exit in ("fail bad(grow(b))", "ok else fail bad(grow(b))\n 0"):
        for owner in ("a", "b"):
            code = MUTATION.format(exit=exit, owner=owner)
            rejects = owner == "b"
            yield code, rejects, rejects
    code = BINDING.format(result="str", exit='return (if true { p=b; "" } else { "" })', catch="")
    yield code, True, False
    code = BINDING.format(result="str!bad(uint)", exit="fail bad(if true { p=b; 1 } else { 2 })", catch=' !bad: ""')
    yield code, False, False


def invoke(binary, source, mode):
    command = [str(binary), "check", "--no-cache", "--json"]
    if mode:
        command.append("--safety-cfg-cutover")
    command.append(str(source))
    done = subprocess.run(command, text=True, capture_output=True, timeout=30)
    report = json.loads(done.stdout)
    errors = [(row["code"], row["line"], row["col"]) for row in fixture_errors(report, source, Path.cwd())]
    return done.returncode, report, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    binaries, compiler_mode = parse_compilers(parser)
    with tempfile.TemporaryDirectory(prefix="scfg_failure_payload_") as directory:
        folder = Path(directory)
        os.environ["QQ_STD"] = str(Path(__file__).resolve().parents[1] / "std")
        fixtures = list(cases())
        for index, (program, ordinary, cutover) in enumerate(fixtures):
            source = folder / f"case_{index}.qq"
            source.write_text(program, encoding="utf-8")
            for mode in ("ordinary", "cutover"):
                rejects = cutover if mode == "cutover" else ordinary
                wanted = [("E130", len(program.splitlines()), 2)] if rejects else []
                for binary in binaries:
                    status, data, errors = invoke(binary, source, mode == "cutover")
                    if status != int(rejects) or data["ok"] is not (status == 0) or errors != wanted:
                        raise GateError(f"{binary} {source.name} in {mode} reported exit {status} and {errors}")
                    if mode == "cutover":
                        check_report(data, status, require_solver_work=True)
                        gate = data["safety_cfg_cutover"]
                        if not gate["frontend_ok"] or not gate["fns_checked"]:
                            raise GateError(f"{binary} {source.name} did not check any function")
    print(f"PASS {len(fixtures)} {compiler_mode} exit operand cases in ordinary and cutover modes")


if __name__ == "__main__":
    main()
