#!/usr/bin/env python3
"""Locate an ambiguous closure-body separator after record typing fails."""

import argparse
import json
from pathlib import Path
import tempfile

from test_branch_peer_inference import ROOT, run


HINT = "A struct literal needs a struct result type. For a braced closure body, remove ':'"
RECORD_ERROR = "struct literal requires a struct type"
BODY = """        use s = b
        _ = s.len
"""
SPAWN = """import std/par
import std/str

fn main() int uses alloc sync:
    b = str.buf_from("hi")
    use t = par.spawn(move ||: {
""" + BODY + """    }) catch:
        _: return 1
    t.join()
    return 0
"""
TYPED = """struct Span: len uint
struct Result:
 h uint
 s Span
 _ uint
read(use, n uint) uint uses alloc:
 b=Span{n}
 s=Span{2}
 f OwnedFn() Result = move ||: {
""" + BODY + """ }
 f().h
main() uses alloc: assert(read(9,1)==9)
"""
GENERIC_GOOD = """struct Box<T>: slot T
take<T>(seed T, callback OwnedFn() Box<T>) Box<T> uses alloc: callback()
wrap<T>(x T) Box<T> uses alloc: take(x, move ||: { slot=x })
main() uses alloc: assert(wrap(7).slot==7)
"""
GENERIC_BAD = """test_callback<T>(x T) uses alloc:
 f OwnedFn() = move ||: { _=x }
 f()
main() uses alloc: test_callback(7)
"""


def check(exe, path, source, codes):
    path.write_text(source, encoding="utf-8")
    result = run(exe, path, "check", "--json")
    data = json.loads(result.stdout)
    errors = data.get("errors", [])
    if (result.returncode, result.stderr, data["ok"], [e["code"] for e in errors]) != (
        int(bool(codes)), "", not codes, codes,
    ):
        raise AssertionError((exe, source, result, data))
    return errors


def check_hint(exe, path, source, codes):
    error = check(exe, path, source, codes)[0]
    offset = source.index("|: {") + 1
    line = source.count("\n", 0, offset) + 1
    col = offset - source.rfind("\n", 0, offset)
    if (error["msg"], error["line"], error["col"], error.get("fix")) != (HINT, line, col, None):
        raise AssertionError((exe, source, error))


def expect_run(exe, path, source):
    path.write_text(source, encoding="utf-8")
    proc = run(exe, path, "run", "-t", "interp")
    if (proc.returncode, proc.stdout, proc.stderr) != (0, "", ""):
        raise AssertionError((exe, source, proc))


def check_record_error(exe, path, source):
    error, = check(exe, path, source, ["E116"])
    if error["msg"] != RECORD_ERROR:
        raise AssertionError((exe, source, error))


def check_block_grammar(exe, path, scoped):
    for op, initial in (("max", 0), ("min", 10)):
        source = scoped.replace("{ n }", f"{{ first=n {op}=9 }}")
        check_record_error(exe, path, source)
        error, = check(exe, path, source.replace("|: {", "| {"), ["E010"])
        if "separator before this assignment" not in error["msg"]: raise AssertionError((exe, source, error))

        for body, result, codes in (
            (f"{op}=7\n  {op}", 7, ["E116", "E108"]),
            (f"n {op}=9\n  n", 9, ["E116"]),
        ):
            block = scoped.replace("{ n }", f"{{ {body} }}").replace("f(0)", f"f({initial})-{result}")
            check_hint(exe, path, block, codes)
            expect_run(exe, path, block.replace("|: {", "| {"))

    chain = scoped.replace("{ n }", "{ n max=n max=9 }")
    check_record_error(exe, path, chain)
    check(exe, path, chain.replace("|: {", "| {"), ["E010"])

    bad_local = """main() uint:
 f Fn(uint,uint) uint = |n uint, let uint|: { let v=n }
 f(0,0)
"""
    check_record_error(exe, path, bad_local)
    check(exe, path, bad_local.replace("|: {", "| {"), ["E010"])

    # In a comma-optional membership list, the colon is part of the empty move header.
    listing = """main() uses alloc:
 other = move || {}
 _ = other in (move ||: { 0 }, other)
"""
    errors = check(exe, path, listing, ["E116", "E116", "E116"])
    if [error["msg"] for error in errors].count(RECORD_ERROR) != 1:
        raise AssertionError((exe, listing, errors))

    # A single f-string token can exceed the byte budget of the block probe.
    fstring = '''import std/str
main() uses alloc:
 f Fn() uint uses alloc = ||: { f"{4}" }
 _=f()
'''
    check_hint(exe, path, fstring, ["E116"])
    check_record_error(exe, path, fstring.replace('f"', 'f"' + "a" * 4100))

    record = """struct Bounds: start, max, min uint
main() int:
 f Fn(uint) Bounds = |seed uint|: { start=seed max=9 min=1 }
 b=f(4)
 if b.start==4 && b.max==9 && b.min==1: return 0
 return 1
"""
    expect_run(exe, path, record)


def check_controls(exe, path):
    reduced = SPAWN.replace(BODY, "        _ = b.len\n")
    check_hint(exe, path, reduced, ["E116"])
    check(exe, path, reduced.replace("||: {", "|| {"), [])
    check_hint(exe, path, SPAWN, ["E116", "E108", "E108", "E123"])
    check(exe, path, SPAWN.replace("||: {", "|| {"), ["E123"])

    check_hint(exe, path, GENERIC_BAD, ["E116"])
    expect_run(exe, path, GENERIC_BAD.replace("||: {", "|| {"))
    expect_run(exe, path, GENERIC_GOOD)
    expect_run(exe, path, TYPED)

    scoped = """main() uint:
 f Fn(uint) uint = |n uint|: { n }
 f(0)
"""
    check_hint(exe, path, scoped, ["E116"])
    expect_run(exe, path, scoped.replace("|: {", "| {"))
    for source in (
        scoped.replace("{ n }", "({ n })"),
        scoped.replace(": { n }", ":\n  { n }"),
        scoped.replace("{ n }", "{ n }.n"),
        scoped.replace("{ n }", "{ first=n, second=2 }"),
        scoped.replace("{ n }", "{ n, // record separator before the close\n }"),
        scoped.replace("{ n }", "{ first: n }"),
        scoped.replace("{ n }", "{ =n }"),
    ):
        check_record_error(exe, path, source)
    check_block_grammar(exe, path, scoped)

    nested = """struct Row: n uint
read(r Row, fallback uint) uint: r.n-fallback
main() uint:
 f Fn() uint = ||: { read(Row{n: 2},2) }
 f()
"""
    bounded = """read(n, max uint) uint: max-n
main() uint:
 f Fn(uint) uint = |n uint|: { read(n max=2) }
 f(2)
"""
    for source in (nested, nested.replace("read(Row{n: 2},2)", "if true: 0 else: 1"), bounded):
        check_hint(exe, path, source, ["E116"])
        expect_run(exe, path, source.replace("|: {", "| {"))

    array = """main() uses alloc:
 f OwnedFn() uint[1] = move ||: { 7 }
 _=f()
"""
    error, = check(exe, path, array, ["E116"])
    if error["msg"] != "expected 'uint[1]' (use '[...]' for array elements)":
        raise AssertionError((exe, error))
    expect_run(exe, path, array.replace("{ 7 }", "[7]"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-closure-body-") as folder:
        path = Path(folder) / "main.qq"
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            check_controls(exe, path)
    print("PASS closure body separator and record controls in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
