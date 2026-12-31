#!/usr/bin/env python3
"""Check the backing of a view selected through a record parameter."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .scfg_test_args import parse_compilers
    from .test_scfg_tuple_returns import sites
else:
    from scfg_test_args import parse_compilers
    from test_scfg_tuple_returns import sites


def getters():
    direct = "pick(i uint,r const *Row) str: r.right"
    yield "named", direct, "pick(r=&row,i=1)", "b"
    yield "temp", "read(x,y uint,r const *Row) str:\n v=r.left\n v", "read(1,2,&row)", "a"
    yield "generic", "get<T>(i uint,r const *Pair<T>) T: r.left", "get(1,&row)", "a"
    forward = direct + "\nrelay(p const *Wrap<Row>,i uint) str: pick(r=&p.inner,i=i)"
    yield "forward", forward, "relay(&outer,1)", "b"
    yield "nested", "pick(i uint,p const *Wrap<Row>) str: p.inner.left", "pick(1,&outer)", "a"
    yield "joined", "pick(f bool,r const *Row) str:\n if f: return r.left\n r.right", "pick(flag,&row)", "ab"
    pads = ",".join(f"p{i}" for i in range(64))
    args = ",".join(["1"] * 64)
    yield "wide", f"pick({pads} uint,r const *Row) str: r.right", f"pick({args},&row)", "b"
    yield "field", direct, "pick(1,&row)", "b"
    yield "slice", "pick(i uint,r const *Row) const []uint: r.right", "pick(1,&row)", "b"
    yield "bytes", "pick(i uint,r *Row) bytes: r.right", "pick(1,&row)", "b"


def cases():
    for name, helper, call, owners in getters():
        array = name == "slice"
        ty = "const []uint" if array else "bytes" if name == "bytes" else "str"
        setup = [" a=[1,2]", " b=[3,4]"] if array else [' use a=str.buf_from("one")', ' use b=str.buf_from("two")']
        effect = "" if array else " uses alloc,mem" if ty == "bytes" else " uses alloc"
        fields = ",".join(f"p{i}" for i in range(64)) + " uint, " if name == "field" else ""
        types = [f"struct Row: {fields}left,right {ty}"]
        row = "Row"
        if name == "generic":
            types = ["struct Pair<T>: left,right T"]
            row = "Pair<str>"
        suffix = "[..]" if array else ".as_str()"
        views = [x + suffix for x in "ab"]
        if ty == "bytes":
            views = [f"bytes({v})" for v in views]
        record = f"{row}{{left={views[0]} right={views[1]}}}"
        binding = " row=" + record
        if name in ("forward", "nested"):
            types.append("struct Wrap<T>: inner T")
            binding = f" outer=Wrap<Row>{{{record}}}"
        lines = ([] if array else ["import std/str"]) + types + helper.splitlines()
        lines.extend([f"run(flag bool) uint{effect}:", *setup, binding, f" v={call}"])
        for owner in "ab":
            mutation = f" {owner}[0]=0" if array else f" {owner}.clear()"
            code = "\n".join([*lines, mutation, " v.len", ""])
            end = len(code.splitlines())
            expected = []
            if owner in owners:
                col = binding.index(owner + suffix) + 1
                expected.append(("E130", end, 2, end - 3, col, end - 1, 2))
            yield f"{name}_{owner}", code, expected


def main():
    tools, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_parameter_returns_") as folder:
        for total, (name, code, expected) in enumerate(cases(), 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(code, encoding="utf-8")
            results = [sites(tool, path) for tool in tools]
            if all(rows == expected for rows in results):
                passed += 1
            else:
                print("FAIL", name, results, "expected", expected)
    print(f"Parameter returns passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
