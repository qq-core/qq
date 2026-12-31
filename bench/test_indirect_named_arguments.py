#!/usr/bin/env python3
"""Check names, arity and error recovery for calls through function values."""
import argparse
from pathlib import Path
import tempfile

from test_generic_parameter_names import ROOT, check


def cases():
    # Swapping two equal types used to silently pass the arguments in source order.
    for kind, label in (("fn", "function pointer"), ("Fn", "closure")):
        yield kind, f"probe(p {kind}(uint,uint) uint) uint: p(right=2,left=1)\n", [
            ("E121", 1, 43, f"unknown named argument 'right' in call to '{label}'"),
            ("E121", 1, 50, f"unknown named argument 'left' in call to '{label}'"),
        ]

    yield "heterogeneous", """pointer(p fn(uint, bool) uint) uint: p(right=true, left=3)
borrowed(b Fn(uint, bool) uint) uint: b(right=true, left=3)
""", [
        ("E121", 1, 46, "unknown named argument 'right' in call to 'function pointer'"),
        ("E121", 1, 57, "unknown named argument 'left' in call to 'function pointer'"),
        ("E121", 2, 47, "unknown named argument 'right' in call to 'closure'"),
        ("E121", 2, 58, "unknown named argument 'left' in call to 'closure'"),
    ]
    yield "arity", "probe(p fn(uint, bool) uint) uint: p(left=3)\n", [
        ("E111", 1, 36, "'function pointer' expects 2 argument(s), got 1"),
        ("E121", 1, 43, "unknown named argument 'left' in call to 'function pointer'"),
    ]
    yield "rejected", "probe(p fn(uint) uint!bad) uint: p<uint>(bad=1)\n", [
        ("E111", 1, 34, "non-generic call takes no type arguments"),
    ]
    yield "unhandled", "probe(p fn(uint) uint!bad) uint: p(1)\n", [
        ("E112", 1, 34, "unhandled error(s) 'bad': propagate with '?' or handle with 'catch'"),
    ]
    yield "accepted", """direct(left uint,right bool) uint: left
probe(p fn(uint,bool) uint,b Fn(uint,bool) uint) uint:
 p(3,false)+b(4,true)+direct(right=false,left=3)
""", []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    failures = []
    with tempfile.TemporaryDirectory(prefix="qq-indirect-named-") as folder:
        for name, text, expected in cases():
            source = Path(folder) / (name + ".qq")
            source.write_text(text, encoding="utf-8")
            for exe in args.qqc.resolve(), args.qq.resolve():
                for flags in (), ("--safety-cfg-cutover",):
                    if issue := check(exe, source, expected, flags):
                        failures.append(f"{name} {exe.name} {flags} {issue}")
    if failures:
        raise SystemExit("\n".join(failures))
    print("PASS indirect arguments and error handling in both checker modes")


if __name__ == "__main__":
    main()
