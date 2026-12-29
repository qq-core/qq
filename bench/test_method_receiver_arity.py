#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check receiver type parameter counts when methods are declared."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DECLARATIONS = {
    "record": "struct Box<T>: value T",
    "pair": "struct Box<T,U>: first T, second U",
    "variant": "enum Box<T>: empty, item(T)",
    "plain_record": "struct Box: value uint",
    "plain_enum": "enum Box: empty",
}


def bad(kind, params, want, got):
    noun = "parameter" if want == 1 else "parameters"
    msg = f"receiver 'Box' expects {want} type {noun}, got {got}. Match the type declaration or omit the list"
    source = f"{DECLARATIONS[kind]}\nBox<{params}>.example() uint: 7\nmain() uint: 0\n"
    return source, ("E111", 2, 1, msg)


CASES = {
    "extra_record": bad("record", "T,U", 1, 2),
    "short_record": bad("pair", "T", 2, 1),
    "extra_enum": bad("variant", "T,U", 1, 2),
    "plain_record": bad("plain_record", "T", 0, 1),
    "plain_enum": bad("plain_enum", "T", 0, 1),
    "unknown": (
        "Box<T>.example() uint: 7\nmain() uint: 0\n",
        ("E100", 1, 1, "unknown receiver type 'Box'"),
    ),
    "unknown_with_rejected_default": (
        "value() uint: 3\nMissing<T>.read(n uint=value()) uint: n\nmain() uint: 0\n",
        [
            ("E108", 2, 24, "default parameter value must be a compile-time constant"),
            ("E100", 2, 1, "unknown receiver type 'Missing'"),
        ],
    ),
    "record_alias": (
        """struct Box<T>: value T
Box<A>.echo(v A) A: v
main() uint:
 b=Box<uint>{7}
 b.echo(3)
""", None,
    ),
    "implicit_enum": (
        """enum Box<T>: empty, item(T)
Box.echo<U>(v T,n U) U: n
main() uint:
 b=Box<uint>.empty
 b.echo(0,1)
""", None,
    ),
    "method_only_params": (
        """struct Box: value uint
Box.echo<A>(v A) A: v
main() uint:
 b=Box{7}
 b.echo(0)
""", None,
    ),
}


IMPORT_FILES = {
    "leaf.qq": "struct Box<T>: value T\nBox<T>.example() T: value\nenum Choice<A,B>: first(A), second(B)\n",
    "left.qq": 'pub import "./leaf.qq": Box, Choice\n',
    "right.qq": 'pub import "./leaf.qq": Box\n',
    "concrete.qq": "struct Box: value uint\n",
    "other.qq": "struct Box<T,U>: first T, second U\nstruct Plain: value uint\niface Sink: write(v uint)\n",
}
IMPORT_CASES = {
    "reexport_diamond": (
        '''pub import "./left.qq": Box
pub import "./right.qq": Box
Box<P>.example() bool: true
original(b const *Box<uint>) uint: b.example()
''', None,
    ),
    "reexport_enum_explicit_params": (
        '''import "./left.qq": Choice
Choice<X,Y>.describe() uint: 1
''', None,
    ),
    "reexport_enum_wrong_arity": (
        '''import "./left.qq": Choice
Choice<A>.describe() uint: 1
''', ("E111", 2, 1, "receiver 'Choice' expects 2 type parameters, got 1. Match the type declaration"),
    ),
    "ambiguous_receiver": (
        '''import "./left.qq": Box
import "./other.qq": Box
Box<T>.example() uint: 1
''', ("E118", 3, 1, "ambiguous receiver type 'Box'. Import it from one module"),
    ),
    "generic_wildcard_with_concrete_selective": (
        '''import "./concrete.qq": Box
import "./leaf.qq".*
Box<T>.example() uint: 1
''', None,
    ),
    "imported_plain_wrong_arity": (
        '''import "./other.qq": Plain
Plain<T>.example() uint: 1
''', ("E111", 2, 1, "receiver 'Plain' expects 0 type parameters, got 1. Declare the method where the type is defined"),
    ),
    "imported_interface_not_receiver": (
        '''import "./other.qq": Sink
Sink<T>.example() uint: 1
''', ("E100", 2, 1, "unknown receiver type 'Sink'"),
    ),
    "qualified_only_receiver": (
        '''import "./left.qq" as left
Box<T>.example() uint: 1
''', ("E100", 2, 1, "unknown receiver type 'Box'"),
    ),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    options = parser.parse_args()
    errors = []
    with tempfile.TemporaryDirectory(prefix="qq-method-receiver-") as work:
        folder = Path(work)
        for name, (source, expected) in (CASES | IMPORT_CASES).items():
            case = folder / name
            case.mkdir()
            if name in IMPORT_CASES:
                for filename, contents in IMPORT_FILES.items():
                    (case / filename).write_text(contents, encoding="utf-8")
            path = case / "client.qq"
            path.write_text(source, encoding="utf-8")
            for label, compiler in (("Stage 0", options.qqc), ("Selfhost", options.qq)):
                for flags in ((), ("--safety-cfg-cutover",)):
                    cmd = [str(compiler.resolve()), "check", "--no-cache", *flags]
                    result = subprocess.run(
                        [*cmd, "--json", path.name], cwd=case, capture_output=True, text=True, timeout=20,
                    )
                    context = f"{name} {label} {flags or 'default'}"
                    try:
                        data = json.loads(result.stdout)
                        rows = [(e["file"], e["code"], e["line"], e["col"], e["msg"]) for e in data.get("errors", ())]
                    except (ValueError, AttributeError, KeyError, TypeError):
                        errors.append(f"{context} expected JSON, got {result.stdout!r} {result.stderr!r}")
                        continue
                    sequence = expected if isinstance(expected, list) else [expected] if expected else []
                    wanted = [(path.name, *row) for row in sequence]
                    if (result.returncode != int(expected is not None)
                            or data.get("ok") != (expected is None) or rows != wanted or result.stderr):
                        errors.append(f"{context} expected {wanted}, got {result.returncode} {data} {result.stderr!r}")
                        continue
                    if wanted:
                        plain = subprocess.run([*cmd, path.name], cwd=case, capture_output=True, text=True, timeout=20)
                        lines = [f"{path.name}:{ln}:{col}: error[{code}]: {msg}" for code, ln, col, msg in sequence]
                        if plain.returncode != 1 or any(line not in plain.stderr for line in lines):
                            errors.append(f"{context} missing text diagnostic in {plain.stderr!r}")
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"PASS {len(CASES) + len(IMPORT_CASES)} receiver declarations in both compilers and both check modes")


if __name__ == "__main__":
    main()
