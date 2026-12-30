#!/usr/bin/env python3
"""Check volatile register types and effect origins in both compiler frontends."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile


REGISTERS = ("byte", "i8", "half", "i16", "word", "i32", "uint", "int")


def cases():
    all_widths = ""
    for ty in REGISTERS:
        all_widths += (
            f"read_{ty}(p const *{ty}) {ty} uses mem mmio: volatile_load(p)\n"
            f"write_{ty}(p *{ty},v {ty}) uses mem mmio: volatile_store(p,v)\n"
        )
    yield all_widths, None
    yield "f(p *bool,q const *f64) f64 uses mem { store(p,true); load(q) }", None
    yield "f(p const *word) word uses mmio: trust { volatile_load(p) }", None
    yield "volatile_load(n uint) uint: n\nf() uint: volatile_load(3)", None
    yield "volatile_store(n uint): _=n\nf(): volatile_store(3)", None

    yield "const ADDR=0x40004001\nf(ADDR uint) uses mem mmio: _=volatile_load(ADDR as const *word)", None
    yield "const ADDR=0x40004000\nf() uses mem mmio: volatile_store((ADDR+4) as *word,1)", None
    for source, width in (
        ("f() uses mem mmio: _=volatile_load(0x40004001 as const *half)", 2),
        ("const ADDR=0x40004000\nf() uses mem mmio: volatile_store((ADDR+2) as *word,1)", 4),
        ("f() uses mem mmio: _=volatile_load(0x40004004 as const *int)", 8),
    ):
        yield source, ("E116", f"volatile register address must be {width}-byte aligned", None)

    for op, source, effect, chain in (
        ("volatile_load", "f(p const *word) word uses mem: volatile_load(p)", "mmio", ["f"]),
        ("volatile_store", "f(p *half) uses mmio: volatile_store(p,2)", "mem", ["f"]),
        ("volatile_load", "f(p const *word) word: trust { volatile_load(p) }", "mmio", ["f"]),
        ("volatile_store", "f(p *word) uses mem: trust { volatile_store(p,1) }", "mmio", ["f"]),
        ("volatile_load", "_r(p *word) word: volatile_load(p)\nf(p *word) word uses mem: _r(p)", "mmio", ["f", "_r"]),
        ("volatile_load", "f(p *word) word uses mem { _=load(p); volatile_load(p) }", "mmio", ["f"]),
    ):
        before, site, _ = source.partition(op)
        origin = (before.count("\n") + 1, len(before.rsplit("\n", 1)[-1]) + 1)
        if not (site):
            raise AssertionError()
        yield source, (
            "E105", f"function 'f' performs undeclared effect(s): {effect}",
            (*origin, f"calling builtin '{op}' requires {effect}", chain),
        )

    for source, code, message in (
        ("f(p const *byte) uses mem mmio: volatile_store(p,1)", "E114", "cannot write through 'const' pointer"),
        ("f(p *byte) uses mem mmio: volatile_store(p,256)", "E116", "out of range for 'byte'"),
        ("f(p *word,n f64) uses mem mmio: volatile_store(p,n)", "E116", "expects 'word', got 'f64'"),
        ("f(p *word) uses mem mmio: volatile_store(p)", "E111", "expects 2 argument(s), got 1"),
        ("f(p *word) uses mem mmio: _=volatile_load(p,3)", "E111", "expects 1 argument(s), got 2"),
        ("f() uses mem mmio: _=volatile_load(7)", "E116", "expects a pointer, got 'uint'"),
    ):
        yield source, (code, message, None)

    for ty in ("bool", "f64", "word[2]", "*word"):
        yield f"f(p const *{ty}) uses mem mmio: _=volatile_load(p)", (
            "E116", "'volatile_load' expects a pointer to an integer register", None,
        )
    yield "f(p const *bool) uses mem mmio: volatile_store(p,false)", (
        "E116", "'volatile_store' expects a pointer to an integer register", None,
    )


def check(qq, mode, source, expected):
    result = subprocess.run(
        [qq, "check", "--no-cache", "--json", *mode, source],
        capture_output=True, text=True, timeout=30,
    )
    if not (result.returncode == int(expected is not None)):
        raise AssertionError((qq, mode, result))
    report = json.loads(result.stdout)
    if expected is None:
        if not (report["ok"]):
            raise AssertionError(report)
        return
    error, = report["errors"]
    code, fragment, origin = expected
    if not (error["code"] == code and fragment in error["msg"]):
        raise AssertionError(error)
    if origin is not None:
        actual = error["origin"]
        if not ((actual["line"], actual["col"], actual["reason"], actual["chain"]) == origin):
            raise AssertionError(error)


def run(stage0, selfhost):
    tests = list(cases())
    with tempfile.TemporaryDirectory(prefix="qq-volatile-") as root:
        path = Path(root, "reg.qq")
        for source, expected in tests:
            path.write_text(source + "\nmain(): _=0\n")
            for qq in (stage0, selfhost):
                for mode in ([], ["--safety-cfg-cutover"]):
                    check(qq, mode, path, expected)
    print(f"PASS {len(tests)} volatile cases in both compilers and both checker modes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True)
    parser.add_argument("--selfhost", required=True)
    args = parser.parse_args()
    run(args.stage0, args.selfhost)
