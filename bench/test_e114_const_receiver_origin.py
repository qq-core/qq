#!/usr/bin/env python3
"""Point to the declaration that returns a const method receiver."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
NOTE = "This function returns a 'const' pointer. Get a mutable reference from the owner."
COUNTER = "struct Counter: n uint\nCounter.bump(): n++\n"
DIRECT = COUNTER + "view(p const *Counter) const *Counter: p\nprobe(p *Counter):\n view(p).bump()\n"
FALLIBLE = COUNTER + """view(p const *Counter, bad bool) const *Counter!missing:
 if bad: fail missing
 p
probe(p *Counter, bad bool)!missing:
 view(p,bad)?.bump()
"""
ONESHOT = """import std/par
import std/vec

main() uint uses alloc sync:
 rxs = vec.new<par.OneShot<uint>>()
 p = par.oneshot<uint>()
 _ = p.send(7)
 rxs.push(p)
 return rxs.ref(0).recv() ?? 0
"""


def cases():
    yield "oneshot", ONESHOT, ("recv", 9, 9, ("std/vec.qq", "Vec<T>.ref("))
    yield "oneshot_mut", ONESHOT.replace("rxs.ref(0)", "rxs.ref_mut(0)"), None
    yield "function", DIRECT, ("bump", 5, 2, (None, "view("))
    yield "function_mut", DIRECT.replace("const *Counter", "*Counter"), None
    yield "fallible", FALLIBLE, ("bump", 7, 2, (None, "view("))
    yield "indirect", COUNTER + "probe(make fn() const *Counter):\n make().bump()\n", ("bump", 4, 2, None)
    branch = DIRECT.replace("probe(p *Counter):", "probe(p *Counter, choose bool):")
    branch = branch.replace(" view(p).bump()", " (if choose: view(p) else: p).bump()")
    yield "branch", branch, ("bump", 5, 2, None)


def definition_line(source, prefix):
    lines = [i for i, line in enumerate(source.splitlines(), 1) if line.startswith(prefix)]
    if len(lines) != 1:
        raise AssertionError((prefix, lines))
    return lines[0]


def expected_row(path, source, row):
    if row is None:
        return []
    method, line, col, declaration = row
    msg = f"cannot call mutating method '{method}' on 'const' receiver"
    result = dict(level="error", code="E114", file=path.name, line=line, col=col, msg=msg)
    if declaration:
        file, prefix = declaration
        decl_source = (ROOT / file).read_text(encoding="utf-8") if file else source
        result["origin"] = dict(file=file or path.name, line=definition_line(decl_source, prefix),
                                col=1, reason=NOTE, chain=[])
    return [result]


def run(binary, path, *args):
    cmd = [binary, "check", "--no-cache", *args, path.name]
    return subprocess.run(cmd, cwd=path.parent, text=True, capture_output=True, timeout=30,
                          env={**os.environ, "QQ_STD": str(ROOT / "std")})


def check(binary, path, expected, cutover):
    mode = ("--safety-cfg-cutover",) if cutover else ()
    result = run(binary, path, "--json", *mode)
    data = json.loads(result.stdout)
    if (result.returncode, result.stderr, data["ok"], data.get("errors", [])) != (
            int(bool(expected)), "", not expected, expected):
        raise AssertionError((binary.name, path.name, mode, data, result.stderr, expected))
    if expected and "origin" in expected[0] and not cutover:
        item = expected[0]
        site = item["origin"]
        primary = f"{path.name}:{item['line']}:{item['col']}: error[E114]: {item['msg']}"
        suffix = f":{site['line']}:{site['col']}: note: {NOTE}"
        terminal = run(binary, path)
        output = (terminal.stdout + terminal.stderr).splitlines()
        notes = [line.removesuffix(suffix) for line in output if line.endswith(suffix)]
        if site["file"].startswith("std/") and len(notes) == 1:
            if Path(notes[0]).samefile(ROOT / site["file"]):
                notes[0] = site["file"]
        if terminal.returncode != 1 or output.count(primary) != 1 or notes != [site["file"]]:
            raise AssertionError((binary.name, path.name, output))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    pair = (args.stage0.resolve(), args.selfhost.resolve())
    if pair[0].samefile(pair[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    count = 0
    with tempfile.TemporaryDirectory(prefix="qq-e114-receiver-") as directory:
        for name, source, row in cases():
            path = Path(directory).resolve() / (name + ".qq")
            path.write_text(source, encoding="utf-8")
            expected = expected_row(path, source, row)
            for cutover in (False, True):
                for binary in pair:
                    check(binary, path, expected, cutover)
                count += 1
    print(f"E114 const receiver origin passed {count}/{count} paired checks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
