#!/usr/bin/env python3
"""Report a saved temporary view once at its owner expression."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from safety_cfg_cutover import ROOT, check_report


HINT = "cannot keep a view of a temporary owner (bind the owner first)"
FORMAT = 'probe(a,b str) uses alloc:\n s str=f"{a}{b}"\n'


def cases():
    yield "cleanup", FORMAT, [(2, 8, 2)]
    yield "reads", FORMAT + ' _=s.len\n _=s.len\n', [(2, 8, 2)]
    yield "branch", FORMAT.replace("a,b str", "a,b str, flag bool") + ' if flag: _=s.len\n _=s.len\n', [(2, 8, 2)]
    yield "copy", FORMAT + ' other=s\n _=other.len\n', [(2, 8, 2)]
    same_line = 'probe(a,b str) uses alloc { left str=f"{a}{b}"; right str=f"{b}{a}"; _=left.len+right.len }\n'
    yield "same_line", same_line, [(1, 38, 29), (1, 59, 49)]
    yield "buffer", 'import std/str\nprobe() uses alloc:\n s str=str.buf_new()\n _=s.len\n', [(3, 8, 2)]
    yield "vector", 'import std/vec\nprobe() uses alloc:\n s const []uint=vec.new<uint>()\n _=s.len\n', [(3, 17, 2)]
    yield "named_owner", 'probe(a,b str) uses alloc:\n owner=f"{a}{b}"\n s str=owner\n _=s.len\n', []


def check(pair, path, fmt, cutover):
    flags = ["--safety-cfg-cutover"] if cutover else []
    results = [subprocess.run([binary, "check", "--no-cache", fmt, *flags, path.name], cwd=path.parent,
                              env={**os.environ, "QQ_STD": str(ROOT / "std")}, capture_output=True, timeout=30)
               for binary in pair]
    a, b = results
    expected = a.stdout
    # Selfhost rechecks these two owner bindings. Keep the full byte comparison.
    edits = {
        "buffer": ([36, 55], "use s_owner=str.buf_new()\n s str=s_owner"),
        "vector": ([36, 66], "use s_owner=vec.new<uint>()\n s const []uint=s_owner"),
    }
    if fmt == "--json" and path.stem in edits:
        report = json.loads(a.stdout)
        row, = report["errors"]
        span, replacement = edits[path.stem]
        binding = row.pop("binding", None)
        row["validated"] = True
        if cutover:
            row["binding"] = binding
        row["suggest"] = dict(p=span, s=replacement)
        expected = json.dumps(report, separators=(",", ":")).encode() + b"\n"
    if (a.returncode, expected, a.stderr) != (b.returncode, b.stdout, b.stderr):
        raise AssertionError((a, b))
    if a.stderr:
        raise AssertionError(a.stderr)
    return a


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    pair = args.stage0.resolve(), args.selfhost.resolve()
    if pair[0].samefile(pair[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")

    count = 0
    with tempfile.TemporaryDirectory(prefix="qq-temporary-view-") as folder:
        for name, text, sites in cases():
            path = Path(folder) / (name + ".qq")
            path.write_text(text, encoding="utf-8")
            for cutover in (False, True):
                result = check(pair, path, "--json", cutover)
                data = json.loads(result.stdout)
                if cutover:
                    check_report(data, result.returncode, require_solver_work=True)
                if (result.returncode, data["ok"]) != (int(bool(sites)), not sites):
                    raise AssertionError((name, data))
                expected = []
                for line, col, binding_col in sites:
                    row = dict(level="error", code="E122", file=path.name, line=line, col=col, msg=HINT)
                    if cutover:
                        where = dict(file=path.name, line=line, col=binding_col)
                        row.update(binding=where)
                    expected.append(row)
                if data.get("errors", []) != expected:
                    raise AssertionError((name, cutover, data.get("errors")))
            if name == "same_line":
                compact = check(pair, path, "--compact", True)
                if compact.returncode != 1:
                    raise AssertionError(compact)
                locations = [line.strip().split(" E122 ", 1)[0] for line in compact.stdout.decode().splitlines()
                             if " E122 " in line]
                if locations != ["1:38", "1:59"] or compact.stdout.count(HINT.encode()) != 2:
                    raise AssertionError(compact.stdout)
            count += 1
    print(f"Temporary view diagnostics passed {count}/{count} paired ordinary and cutover cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
