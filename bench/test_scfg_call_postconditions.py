#!/usr/bin/env python3
"""Check that call outputs bind fresh views and retain their invalidation."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from safety_cfg_cutover import ROOT, check_report, function_coverage, signature


TOML_FRESH = r'''import std/str
import std/toml
import std/vec
main() int uses alloc:
 pool=str.buf_new()
 table=vec.new<toml.Kv>()
 toml.parse_inline_table("{ a = 1 }",&table,&pool) !badtoml: return 1
 if table.len!=1: return 2
 if table.get(0).key!="a" || table.get(0).val!="1": return 3
 ap=str.buf_new()
 array=vec.new<str>()
 toml.parse_str_array("[\"\\t\", 'raw']",&array,&ap) !badtoml: return 4
 if array.len!=2 || array.get(0)!="\t" || array.get(1)!="raw": return 5
 0
'''

TOML_SCOPED_FRESH = '''import std/str
import std/toml
import std/vec
main() int uses alloc:
 for raw in ["{ k = 1 }", "{ k = 2 }"]:
  pool=str.buf_with_cap(1)
  start=pool.len
  if pool.len>=pool.cap: return 3
  table=vec.new<toml.Kv>()
  toml.parse_inline_table(raw,&table,&pool) !badtoml: return 2
  if table.get(0).key!="k"||pool.len<=start: return 1
 0
'''


TOML_DISCARDED_FRESH = '''import std/toml
main() int uses alloc:
 pool=str.buf_new()
 table=vec.new<toml.Kv>()
 _=toml.parse_inline_table("{ k = 1 }",&table,&pool) !badtoml: return 2
 if table.get(0).key!="k": return 1
 0
'''


TOML_SHADOWED_FRESH = '''import std/toml
main() int uses alloc:
 pool=str.buf_from("outer")
 if pool.len!=5: return 3
 pool str.Buf = str.buf_new()
 table=vec.new<toml.Kv>()
 _=toml.parse_inline_table("{k=1}",&table,&pool) !badtoml: return 2
 if table.get(0).key!="k": return 1
 0
'''


TOML_EARLIER = '''import std/str
import std/toml
import std/vec
read() byte uses alloc:
 pool=str.buf_from("prior")
 old=pool.as_str()
 table=vec.new<toml.Kv>()
 toml.parse_inline_table("{ a = 1 }",&table,&pool) !badtoml: return 0
 old[0]
'''

TOML_LATER = r'''import std/str
import std/toml
import std/vec
read() byte uses alloc:
 pool=str.buf_new()
 array=vec.new<str>()
 toml.parse_str_array("[\"\\t\"]",&array,&pool) !badtoml: return 0
 pool.push("later")
 array.get(0)[0]
'''


def report(binary, source):
    run = subprocess.run(
        [str(binary), "check", "--no-cache", "--json", "--safety-cfg-cutover", str(source)],
        cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
        capture_output=True, text=True, timeout=60,
    )
    try:
        data = json.loads(run.stdout)
    except json.JSONDecodeError as error:
        raise AssertionError((binary, source, run.returncode, run.stdout[-1000:], run.stderr[-1000:])) from error
    rows = check_report(data, run.returncode, require_solver_work=True)
    marker = data["safety_cfg_cutover"]
    assert marker["frontend_ok"], (binary, source.name, rows[:4])
    assert function_coverage(marker, source, ROOT)[source.resolve()][2] > 0, (binary, source.name)
    return rows


def check_pair(pair, source, directory, expected):
    left, right = (report(binary, source) for binary in pair)
    assert signature(left, directory) == signature(right, directory), (source.name, left[:4], right[:4])
    got = sorted((row["code"], row["line"], row["col"]) for row in left)
    assert all(Path(row["file"]).resolve() == source.resolve() for row in left), (source.name, left[:4])
    assert got == expected, (source.name, got[:8], expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    pair = args.stage0.resolve(), args.selfhost.resolve()
    if pair[0].samefile(pair[1]):
        parser.error("Stage 0 and Selfhost must be distinct binaries")
    probes = (
        ("toml_fresh", TOML_FRESH, []),
        ("toml_scoped_fresh", TOML_SCOPED_FRESH, []),
        ("toml_discarded_fresh", TOML_DISCARDED_FRESH, []),
        ("toml_shadowed_fresh", TOML_SHADOWED_FRESH, []),
        ("toml_earlier", TOML_EARLIER, [("E130", 9, 2)]),
        ("toml_later", TOML_LATER, [("E130", 9, 2)]),
    )
    with tempfile.TemporaryDirectory(prefix="qq_scfg_call_postconditions_") as tmp:
        directory = Path(tmp)
        for name, text, expected in probes:
            source = directory / f"{name}.qq"
            source.write_text(text, encoding="utf-8")
            check_pair(pair, source, directory, expected)
        check_pair(pair, ROOT / "std/toml.qq", directory, [])
    print("PASS paired SCFG call output freshness and invalidation checks")


if __name__ == "__main__":
    main()
