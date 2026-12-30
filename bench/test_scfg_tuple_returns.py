#!/usr/bin/env python3
"""Check the origin and invalidation of unpacked return fields."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .scfg_cutover_report import check_fixture_paths, check_report
    from .scfg_test_args import parse_compilers
else:
    from scfg_cutover_report import check_fixture_paths, check_report
    from scfg_test_args import parse_compilers


SOURCE = """import std/str
pair(a,b str) (str,str): (a,b)
flip<T>(x,y T) (T,T): (y,x)
twice(a,b str) (str,str): (a,a)
fixed(a str) (str,str): (a,"text")
first<T>(a T,n uint) (T,uint): (a,n)
probe(a,b *str.Buf,flag bool) uint uses alloc:
"""


def cases():
    for name, call, sources in (
        ("named", "pair(b=b.as_str(),a=a.as_str())", ("a", "b")),
        ("generic", "flip(a.as_str(),b.as_str())", ("b", "a")),
        ("repeated", "twice(a.as_str(),b.as_str())", ("a", "a")),
        ("static", "fixed(a.as_str())", ("a", "")),
        ("scalar", "first(a.as_str(),1)", ("a",)),
    ):
        for index, origins in enumerate(sources):
            unpack = "v,_" if index == 0 else "_,v"
            for owner in "ab":
                binding = f" {unpack}={call}"
                code = SOURCE + binding + f'\n {owner}.push("more")\n v.len\n'
                line = len(code.splitlines())
                expected = []
                if owner in origins:
                    col = binding.index(f"{owner}.as_str()") + 1
                    expected.append(("E130", line, 2, line - 2, col, line - 1, 2))
                yield f"{name}_{index}_{owner}", code, expected
    yield "scalar_only", SOURCE + ' t=first(a.as_str(),1)\n _,n=t\n a.push("more")\n n\n', []

    for name, ty, view, effect in (
        ("slice", "[]uint", "[..]", ""),
        ("bytes", "bytes", ".as_str()", " uses alloc,mem"),
    ):
        setup = " a=[1,2]\n b=[3,4]\n c=[5,6]\n"
        header = f"pair(x,y {ty}) ({ty},{ty}): (x,y)\n"
        args = "flag bool"
        if ty == "bytes":
            header = "import std/str\n" + header
            args = "a,b,c *str.Buf,flag bool"
            setup = ""
        header += f"probe({args}) uint{effect}:\n" + setup
        a, b, c = (f"bytes({x}{view})" if ty == "bytes" else x + view for x in "abc")
        header += f" saved={a}\n if flag: saved={c}\n"
        for unpack, sources in (("v,_", "ac"), ("_,v", "b")):
            prefix = header + f" {unpack}=pair(saved,{b})\n"
            for owner in "abc":
                mutation = f'{owner}.push("more")' if ty == "bytes" else f"{owner}[0]=0"
                code = prefix + f" {mutation}\n v.len\n"
                lines = code.splitlines()
                expected = []
                if owner in sources:
                    at, col = next((i, s.index(owner + view) + 1) for i, s in enumerate(lines, 1) if owner + view in s)
                    expected.append(("E130", len(lines), 2, at, col, len(lines) - 1, 2))
                yield f"{name}_{unpack.index('v')}_{owner}", code, expected


def sites(binary, path):
    result = subprocess.run(
        [binary, "check", "--json", "--no-cache", "--safety-cfg-cutover", path.name],
        cwd=path.parent, env=dict(os.environ, QQ_STD=str(Path(__file__).resolve().parents[1] / "std")),
        capture_output=True, text=True, timeout=30,
    )
    data = json.loads(result.stdout)
    rows = check_report(data, result.returncode, require_solver_work=True)
    check_fixture_paths(rows, path, path.parent)
    if not data["safety_cfg_cutover"]["frontend_ok"]:
        raise ValueError((path.name, rows))
    return [(r["code"], r["line"], r["col"], r["binding"]["line"], r["binding"]["col"],
             r["mutation"]["line"], r["mutation"]["col"]) for r in rows]


def main():
    binaries, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_tuple_returns_") as folder:
        for total, (name, code, expected) in enumerate(cases(), 1):
            entry = Path(folder) / f"{name}.qq"
            entry.write_text(code, encoding="utf-8")
            actual = [sites(binary, entry) for binary in binaries]
            if all(report == expected for report in actual):
                passed += 1
            else:
                print("FAIL", name, actual, "expected", expected)
    print(f"Tuple return fields passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
