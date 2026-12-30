#!/usr/bin/env python3
"""Check which local backs a returned view after replacing a record field."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .scfg_test_args import parse_compilers
    from .test_scfg_tuple_returns import sites
else:
    from scfg_test_args import parse_compilers
    from test_scfg_tuple_returns import sites


def cases():
    for ty, field, mode in (("str", "", "join"), ("[]uint", ".pair", "join"),
                            ("bytes", "", "copy"), ("str", "", "replace")):
        array = ty == "[]uint"
        args = "f,g bool" if mode != "replace" else "f bool"
        effect = "" if array else " uses alloc,mem" if ty == "bytes" else " uses alloc"
        lines = [] if array else ["import std/str"]
        lines.append(f"struct Pair: left,right {ty}")
        if field:
            lines.extend(["struct Outer: pair Pair", f"make(x,y {ty}) Outer: Outer{{Pair{{x,y}}}}"])
        else:
            body = "Pair{right=y left=x}"
            if mode == "copy":
                body = f"\n r={body}\n saved=r\n saved"
            lines.append(f"make(x,y {ty}) Pair:" + (body if mode == "copy" else " " + body))
        lines.append(f"run({args}) uint{effect}:")
        for owner in "abcd":
            lines.append(f" {owner}=[1,2]" if array else f' use {owner}=str.buf_from("{owner}")')
        views = [f"{x}[..]" if array else f"{x}.as_str()" for x in "abcd"]
        if ty == "bytes":
            views = [f"bytes({v})" for v in views]
        a, b, c, d = views
        update = "" if mode == "replace" else "if g: "
        lines.extend([f" s={a}", f" if f: s={b}", f" r=make(y={d},x=s)",
                      f" {update}r{field}.left={c}", f" v=r{field}.left"])
        for owner in "abcd":
            mutation = f" {owner}[0]=0" if array else f' {owner}.push("more")'
            source = "\n".join([*lines, mutation, " v.len", ""])
            end = len(source.splitlines())
            expected = []
            if owner in ("c" if mode == "replace" else "abc"):
                part = owner + ("[..]" if array else ".as_str()")
                line, col = next((i, row.index(part) + 1) for i, row in enumerate(source.splitlines(), 1) if part in row)
                expected = [("E130", end, 2, line, col, end - 1, 2)]
            yield f"{'array' if array else ty}_{mode}_{owner}", source, expected


def main():
    tools, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_backing_") as folder:
        for total, (name, code, expected) in enumerate(cases(), 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(code, encoding="utf-8")
            results = [sites(tool, path) for tool in tools]
            if all(rows == expected for rows in results):
                passed += 1
            else:
                print("FAIL", name, results, "expected", expected)
    print(f"Record backing passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
