#!/usr/bin/env python3
"""Check retained vector contents without treating them as destination aliases."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from safety_cfg_cutover import ROOT, check_report, function_coverage


SOURCE = """import std/str
import std/vec

retain(first,second str,out *vec.Vec<str>) uses alloc:
 out.push(first)
 out.push(second)

maybe(p const *str.Buf,t bool) ?str:
 if t: return p.as_str()
 none

check(t bool) byte uses alloc:
 a=str.buf_from("first")
 b=str.buf_from("second")
 out=vec.new<str>()
 value=maybe(&a,t) ?? "other"
 retain(value,b.as_str(),&out)
 {owner}.push("x")
 {read}
"""
CASES = (
    ("unrelated", "b", "a.as_str()[0]", ()),
    ("retained_second", "b", "out[1][0]", ("E130",)),
    ("retained_conditional", "a", "out[0][0]", ("E130",)),
)
MIXED = """import std/vec
{decl}struct Row: key,val str, kind {kind}
fill(source str,out *vec.Vec<Row>) uses alloc:
 first=source[0..1]
 out.push(Row{{first,first,{a}}})
 second=source[1..2]
 out.push(Row{{second,second,{b}}})
{hold} third=source[2..3]
 out.push(Row{{third,third,{a}}})
{read}"""


def check(binary, path, expected, functions):
    run = subprocess.run(
        [str(binary), "check", "--no-cache", "--json", "--safety-cfg-cutover", str(path)],
        cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
        capture_output=True, text=True, timeout=30,
    )
    data = json.loads(run.stdout)
    rows = check_report(data, run.returncode, require_solver_work=True)
    marker = data["safety_cfg_cutover"]
    assert marker["frontend_ok"] and function_coverage(marker, path, ROOT)[path][2] == functions, marker
    found = [(Path(row["file"]).resolve(), row["code"], row["line"], row["col"]) for row in rows]
    assert found == [(path, *site) for site in expected], (binary, path, found)


def cases():
    for name, owner, read, expected in CASES:
        source = SOURCE.format(owner=owner, read=read)
        yield name, source, [(code, len(source.splitlines()), 2) for code in expected], 3
    boolean = dict(decl="", kind="bool", a="true", b="false")
    enum = dict(decl="enum Kind: first_, second_\n", kind="Kind", a=".first_", b=".second_")
    yield "mixed_bool", MIXED.format(**boolean, hold="", read=""), [], 1
    yield "mixed_enum", MIXED.format(**enum, hold="", read=""), [], 1
    held = MIXED.format(**enum, hold=" before=out.as_const_slice()\n", read=" _=before.len\n")
    yield "mixed_held_slice", held, [("E130", 9, 9), ("E130", 11, 2), ("E130", 12, 4)], 1
    getter = "table(p const *vec.Vec<Row>) const []Row: p.as_const_slice()\n"
    relayed = MIXED.format(
        **enum, hold=" alias=out\n before=table(alias)\n", read=" _=before.len\n",
    ).replace("fill(", getter + "fill(")
    yield "mixed_held_relayed_slice", relayed, [
        ("E130", 10, 8), ("E130", 11, 15), ("E130", 13, 2), ("E130", 14, 4),
    ], 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    pair = args.stage0.resolve(), args.selfhost.resolve()
    if pair[0].samefile(pair[1]):
        parser.error("Stage 0 and Selfhost need distinct binaries")
    with tempfile.TemporaryDirectory(prefix="scfg_retained_vector_") as tmp:
        fixtures = list(cases())
        for name, source, expected, functions in fixtures:
            path = (Path(tmp) / f"{name}.qq").resolve()
            path.write_text(source, encoding="utf-8")
            for binary in pair:
                check(binary, path, expected, functions)
    print(f"PASS {len(fixtures)} paired retained-vector store cases")


if __name__ == "__main__":
    main()
