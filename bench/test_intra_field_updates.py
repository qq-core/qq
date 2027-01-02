# SPDX-License-Identifier: Apache-2.0
"""Verify retained field reads across indexed copies and alternative updates."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
from textwrap import indent

from scfg_test_args import parse_compilers

CI_SUITE = "pair"

ROW = "struct Row: a,b uint, mark *uint\n"
START = "main():\n x uint=0\n r=Row{mark=&x}\n"


def cases():
    fresh, changed = "r.mark=&r.b", "r.mark=&r.a\nr.a=2"
    for label, left, right in (
        ("first", changed, fresh), ("last", fresh, changed),
        ("renew", "r.mark=&r.a", fresh),
    ):
        body = f"set(r *Row,flag bool):\n if flag:\n{indent(left, '  ')}\n else:\n{indent(right, '  ')}\n"
        prior = " r.mark=&r.a\n r.a=1\n" if label != "last" else ""
        yield label, ROW + body + START + prior + " set(&r,true)\n _=r.mark\n", label != "renew"

    for label, setup, place in (
        ("into", "items=[Row{mark=&x}]\n items[0]=r", "items[0]"),
        ("from", "items=[r]\n copy=items[0]", "copy"),
        ("nested", "items=[Pair{row=Row{mark=&x}}]\n items[0].row=r", "items[0].row"),
    ):
        prefix = ROW + ("struct Pair: tag uint,row Row\n" if label == "nested" else "")
        init = prefix + START + f" r.mark=&r.a\n {setup}\n"
        for field in ("a", "b"):
            yield f"{label}-{field}", init + f" {place}.{field}=3\n _={place}.mark\n", field == "a"
        if label == "nested":
            yield "restore", init + f" {place}.a=3\n {place}.mark=&x\n _={place}.mark\n", False

    code = (
        ROW
        + "struct Segment: data Row[1]\nstruct Pair: first Row[1],other Segment[1]\n"
        + START
        + " r.mark=&r.a\n"
        " spare uint=0\n"
        " items=Pair{first=[Row{mark=&x}] other=[Segment{data=[Row{mark=&spare}]}]}\n"
        " items.other[0].data[0]=r\n"
        " items.first[0].a=3\n"
        " _=items.first[0].mark\n"
    )
    yield "disjoint_arrays", code, False

    code = ROW + START + " r.mark=&r.a\n items=[Row{mark=&x}]\n items[0]=r\n copy=items[0]\n copy.a=3\n _=copy.mark\n"
    yield "extract_record", code, True


def check(tool, path, line, required):
    run = subprocess.run([tool, "check", "--no-cache", "--json", path],
                         text=True, capture_output=True, timeout=30)
    data = json.loads(run.stdout)
    rows = data.get("errors", [])
    actual = [(r["level"], r["code"], r["line"], r["col"], r.get("mutation", {}).get("line"))
              for r in rows]
    expected = [("error", "E130", line, 4, line - 1)] if required else []
    return (run.returncode == int(required) and data["ok"] is not required
            and all(Path(r["file"]).resolve() == path for r in rows) and actual == expected)


def main():
    tools, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    passed = 0
    with tempfile.TemporaryDirectory() as tmp:
        for count, (name, source, required) in enumerate(cases(), 1):
            path = Path(tmp).resolve() / f"{name}.qq"
            path.write_text(source)
            results = [check(tool, path, len(source.splitlines()), required) for tool in tools]
            if all(results):
                passed += 1
            else:
                print(name, "failed for", [t.name for t, ok in zip(tools, results) if not ok])
    print(f"{passed}/{count} {mode} field updates")
    return int(passed != count)


if __name__ == "__main__":
    raise SystemExit(main())
