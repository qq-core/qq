#!/usr/bin/env python3
"""Reject a generic arity mismatch before checking its specialization."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BODY = ' comptime_error("unexpected specialization")\n 42\n'
CONTROL = """struct Pair<A,B>: x A, y B
enum Mark<T>: Empty, Value(T)
keep<T>(x T) T: x
Pair.get() B: y
Mark.value_id<U>(x U) U: x
main() uint:
 p=Pair<byte,uint>{7,9}
 m Mark<uint>=.Value(5)
 _ = keep<byte>.size + sizeof(keep<uint>)
 n = Pair<byte,uint>.field_count + Mark<uint>.variant_count
 n + keep(17) + keep<uint>(4) + p.get() + uint(m.value_id<byte>(p.x))
"""
ITERATOR = "main():\n it = Iter{42}\n for x in it: _ = x\n"


def arity(name, expected, supplied):
    return ("E111", f"'{name}' expects {expected} type argument(s), got {supplied}")


def mismatches():
    yield (
        "reflected_fields", "struct Pair<A,B>: x A, y B\nmain():\n for f in Pair<uint>.fields: _ = missing\n",
        arity("Pair", 2, 1),
    )
    yield (
        "reflected_variants", "enum Mark<T>: yes(T), no\nmain():\n for v in Mark<uint,byte>.variants: _ = missing\n",
        arity("Mark", 1, 2),
    )
    yield ("struct_type", "struct Pair<T,U>: x T, y U, other Missing\nread(p Pair<uint>) uint: 0\n", arity("Pair", 2, 1))
    yield ("enum_type", "enum Tag<T>: value(T), other(Missing)\nread(t Tag<uint,byte>) uint: 0\n", arity("Tag", 1, 2))
    yield ("call", "choose<T>() uint:\n" + BODY + "main(): _ = choose<uint,byte>()\n", arity("choose", 1, 2))
    yield ("reference", "choose<T,U>() uint:\n" + BODY + "main(): _ = choose<uint>\n", arity("choose", 2, 1))
    receivers = (
        ("struct", "struct Box<T>: value T\n", "Box<T>", "Box<uint>{42}"),
        ("enum", "enum Tag<T>: value(T)\n", "Tag<T>", "Tag<uint>.value(42)"),
    )
    for kind, decl, recv, expr in receivers:
        init = f"main():\n v = {expr}\n"
        yield (
            f"{kind}_method", decl + f"{recv}.take<U,V>() uint:\n" + BODY + init + " _ = v.take<uint>()\n",
            arity("take", 2, 1),
        )
        yield (
            f"bare_{kind}_method", decl + f"{recv}.take<U>() uint:\n" + BODY + init + " _ = v.take\n",
            arity("take", 1, 0),
        )
        yield (
            f"{kind}_no_fallback",
            decl + "take<U,V>() uint:\n" + BODY + f"{recv}.take<U>() uint: 42\n"
            + f"{recv}.probe() uint: take<uint,byte>()\n" + init + " _ = v.probe()\n",
            arity("take", 1, 2),
        )
    yield (
        "implicit_iterator", "struct Iter: value uint\nIter.next<T>() ?uint: none\n" + ITERATOR,
        ("E116", "cannot iterate over value of type 'Iter'"),
    )
    yield (
        "generic_function_field", "pick<A,B>() uint: 1\nmain(): _ = pick<byte>.fields\n",
        arity("pick", 2, 1),
    )
    yield (
        "unknown_specialization", "main(): _ = missing<Unknown>.fields\n",
        ("E108", "generic type arguments require a generic function or type"),
    )


def check(compiler, work, name, source, expected=()):
    path = work / (name + ".qq")
    path.write_text(source, encoding="utf-8")
    result = subprocess.run(
        [compiler, "check", "--no-cache", "--json", path.name], cwd=work,
        env=dict(os.environ, QQ_STD=str(ROOT / "std")), capture_output=True, text=True, timeout=20,
    )
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{compiler.name} {name}: {exc}, stderr={result.stderr!r}") from exc
    got = tuple((row["code"], row["msg"]) for row in report.get("errors", ()))
    if (result.returncode, report["ok"], got, result.stderr) != (int(bool(expected)), not expected, expected, ""):
        raise SystemExit(f"{compiler.name} {name}: expected {expected!r}, got rc={result.returncode} {got!r} {result.stderr!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-specialization-arity-") as directory:
        work = Path(directory)
        for compiler in (args.qqc.resolve(), args.qq.resolve()):
            check(compiler, work, "mixed_reflection",
                  "struct P<A,B>: x A, y B\nstruct R: y byte\nmain():\n for g in R.fields: _ = g.name\n"
                  " x = 12\n for f in (P<byte>,x).fields: _ = f.name\n",
                  (("E108", "generic type arguments require a generic function or type"),
                   ("E109", "type '(<err>, uint)' has no field or method 'fields'")))
            check(compiler, work, "reflected_layout",
                  "struct Box<T>: item T\nstruct P<T>: x T, y Missing\n"
                  "main():\n for f in Box<P<byte>>.fields: _ = f.name\n",
                  (("E102", "unknown type 'Missing'"),))
            check(compiler, work, "correct_arity", CONTROL)
            check(compiler, work, "receiver_only_iterator", "struct Iter<T>: value T\nIter<T>.next() ?T: none\n"
                  + ITERATOR.replace("Iter{", "Iter<uint>{"))
            for name, receiver, call in (("call", "", ""), ("method", "Box.", "Box{1}.")):
                check(compiler, work, "mixed_" + name,
                      f"struct Box: n uint\n{receiver}read<T>(x uint) uint: x\nmain(): _={call}read<int,bool>(missing)\n",
                      (arity("read", 1, 2), ("E108", "undefined identifier 'missing'")))
            for name, source, expected in mismatches():
                check(compiler, work, name, source, (expected,))
            check(compiler, work, "enum_method_before_property",
                  "enum Tag: empty\nTag.size() uint: 7\nmain():\n t = Tag.empty\n _ = t.size\n",
                  (("E116", "method 'size' must be called"),))
    print("PASS generic arity checking and recovery in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
