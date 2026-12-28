#!/usr/bin/env python3
"""Check which declaration or type owns a forwarded effect list."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MESSAGE = "'uses ..name' needs a function or method definition. List the effects explicitly here"

SIGNATURES = """iface Visit:
 apply(cb Fn() uint uses io) uint uses sync ..cb io
 leaves() uint
extern apply(cb fn() uint) uint uses sync .. cb io req true
main() uint: 7
"""

BRACED = """iface Visit {
 first(cb Fn() uint) uint uses .. second(cb Fn() uint) uint uses ..cb,
 third(cb Fn() uint) uint uses ..
 fourth(cb Fn() uint) uint uses ..cb
}
extern done() uint uses .. req true
extern next(cb fn() uint) uint uses ..cb
main() uint: 7
"""

PIPE = """extern apply(cb fn() uint) uint uses sync|..cb io
main() uint: 7
"""


RETURN_SIGNATURES = """iface Visit:
 apply(cb Fn() uint uses io) OwnedFn() uses alloc, ..cb
 leaves() uint
extern apply(cb fn() uint) ?OwnedFn() uses ..cb
main() uint: 7
"""

ROUTED_RETURNS = (
    ("OwnedFn()", "..f, alloc", "move || {}"),
    ("?OwnedFn()", "alloc, ..f", "none"),
    ("OwnedFn() ?OwnedFn()", "alloc ..f", "move || { none }"),
    ("?fn() ?OwnedFn()", "alloc, ..f", "none"),
    ("?OwnedFn() uses io", "alloc, ..f req true ens true", "none"),
    ("OwnedFn() ?OwnedFn() uses io", "alloc, ..f", "move || { none }"),
)

CALLABLE_TYPE_RECOVERY = (
    ("apply(f Fn() uint %s, n uint) uint: n\n", "uses io, ..f", "uses io"),
    ("apply(f Fn() uint %s n:uint) uint: n\n", "uses ..", ""),
    ("apply(f ?Fn() uint %s=none, n uint=7) uint: n\n", "uses .. f", "uses io"),
    ("apply(f ?Fn() uint %s=(none), n uint=7) uint: n\n", "uses .. req", "uses io"),
    ("apply(f OwnedFn() uint %s, n uint) uint uses alloc: n\n", "uses alloc .. f", "uses alloc"),
    ("make() (OwnedFn() uint %s) uses alloc: move || { 7 }\n", "uses ..f", "uses io"),
    ("make() (OwnedFn() uint %s) uses alloc: move || { 7 }\n", "uses .. ens, ..cb", "uses io"),
    ("make() ?(Fn(Fn() %s)) : none\n", "uses alloc, ..f", "uses alloc"),
)

OUTSIDE_RECOVERY = (
    "struct Wrap<T>: value T\nmake(f Fn()) Wrap<OwnedFn() uses alloc, ..f>: trap()\n",
    "main() uint:\n cb Fn() uint uses ..f=|| 7\n cb()\n",
    "apply(f fn() uint uses ..f, n uint) uint: n\n",
)


def check(exe: Path, source: Path) -> tuple[int, list[tuple]]:
    result = subprocess.run(
        [exe, "check", "--json", source.name],
        cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1"),
        capture_output=True, text=True, timeout=25, check=False,
    )
    if not result.stdout or result.stderr:
        raise AssertionError((exe, result))
    row = json.loads(result.stdout)
    if row["ok"] != (result.returncode == 0):
        raise AssertionError((exe, row))
    return result.returncode, [
        (e["code"], e["line"], e["col"], e["msg"], e.get("fix"))
        for e in row.get("errors", [])
    ]


def check_callable_returns(exe: Path, source: Path) -> None:
    def spelling(result: str, effects: str, body: str) -> tuple[int, list[tuple]]:
        body = body if body.startswith("\n") else " " + body
        source.write_text(
            f"make(f Fn() uses io) {result} uses {effects}:{body}\n"
            "main() uint: 7\n",
            encoding="utf-8",
        )
        rc, errors = check(exe, source)
        return rc, [(code, msg) for code, _, _, msg, _ in errors]

    for result, effects, body in ROUTED_RETURNS:
        # A parenthesized result already gives the clause to the declaration.
        expected = spelling(f"({result})", effects, body)
        if not all(int(code[1:]) >= 100 for code, _ in expected[1]):
            raise AssertionError(expected)
        actual = spelling(result, effects, body)
        if actual != expected:
            raise AssertionError((exe, result, effects, actual, expected))

    result = "OwnedFn() ?OwnedFn() uses io"
    body = "\n v=Vec<uint>{}\n v.push(7)\n 7"
    expected = spelling(f"({result})", "alloc, ..f", body)
    if ("E116", f"type mismatch: expected '{result}', got 'uint'") not in expected[1]:
        raise AssertionError(expected)
    if spelling(result, "alloc, ..f", body) != expected:
        raise AssertionError((exe, expected))

    source.write_text(
        "keep(f OwnedFn() uses io) OwnedFn() uses io: f\nmain() uint: 7\n",
        encoding="utf-8",
    )
    if check(exe, source) != (0, []):
        raise AssertionError(exe)


def check_callable_type_recovery(exe: Path, source: Path) -> None:
    for template, unsupported, explicit in CALLABLE_TYPE_RECOVERY:
        program = template % unsupported
        source.write_text(program, encoding="utf-8")
        expected = [
            ("E010", 1, marker.start() + 1, MESSAGE, None)
            for marker in re.finditer(r"\.\.", program)
        ]
        actual = check(exe, source)
        if actual != (1, expected):
            raise AssertionError((exe, program, actual))
        source.write_text(template % explicit, encoding="utf-8")
        if check(exe, source) != (0, []):
            raise AssertionError((exe, template, explicit))

    # A missing spread target must leave the next parameter and its default intact.
    for name in ("n", "req"):
        program = f"extern apply(f Fn() uint uses .. {name}:uint=7) uint\n"
        source.write_text(program, encoding="utf-8")
        expected = [
            ("E010", 1, program.index("..") + 1, MESSAGE, None),
            ("E014", 1, program.index("=") + 1, "default parameter values are not allowed here", None),
        ]
        actual = check(exe, source)
        if actual != (1, expected):
            raise AssertionError((exe, program, actual))

    for program in OUTSIDE_RECOVERY:
        source.write_text(program, encoding="utf-8")
        rc, errors = check(exe, source)
        if rc != 1 or not errors or any(msg == MESSAGE for _, _, _, msg, _ in errors):
            raise AssertionError((exe, program, errors))


def check_forward_contracts(exe: Path, source: Path) -> None:
    declarations = (
        ("apply(cb Fn() uint) uint uses .. req true: cb()", "req"),
        ("apply(cb Fn() uint) uint uses sync, .. ens (true) { return cb() }", "ens"),
        ("apply(cb Fn() uint) uint uses .. req ready() ens true: cb()", "req"),
        ("Gate.apply(cb Fn() uint, n uint) uint uses .. req n>0: cb()", "req"),
        ("apply(cb Fn() uint, n byte) uint uses sync .. req uint(n)>0: cb()", "req"),
    )
    supporting = "\nstruct Gate: x uint\nready() bool: true\n"
    for declaration, keyword in declarations:
        source.write_text(declaration + supporting, encoding="utf-8")
        col = declaration.index(".. ") + len(".. ") + 1
        expected = (1, [("E011", 1, col, f"expected callback parameter name, found '{keyword}'", None)])
        if check(exe, source) != expected:
            raise AssertionError((exe, declaration))
        clean = declaration.replace("uses .. ", "").replace(", .. ", " ").replace(".. ", "")
        source.write_text(clean + supporting, encoding="utf-8")
        if check(exe, source) != (0, []):
            raise AssertionError((exe, declaration))

    for name, suffix in (("req", "req(true)"), ("ens", "io ens true"), ("req", "")):
        program = f"apply({name} Fn() uint) uint uses ..%s{name} {suffix}: {name}()\n"
        results = []
        for spacing in ("", " "):
            source.write_text(program % spacing, encoding="utf-8")
            rc, errors = check(exe, source)
            if not all(int(code[1:]) >= 100 for code, *_ in errors):
                raise AssertionError((exe, program, errors))
            results.append((rc, [(code, msg) for code, _, _, msg, _ in errors]))
        if results[0] != results[1]:
            raise AssertionError((exe, program, results))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    clean = re.sub(r"\.\. ?cb ", "", SIGNATURES)
    with tempfile.TemporaryDirectory(prefix="qq-forwarded-effect-context-") as tmp:
        source = Path(tmp) / "headers.qq"
        for program in (SIGNATURES, BRACED, PIPE, RETURN_SIGNATURES, clean):
            source.write_text(program, encoding="utf-8")
            expected = [
                ("E010", i, marker.start() + 1, MESSAGE, None)
                for i, line in enumerate(program.splitlines(), 1)
                for marker in re.finditer(r"\.\.", line)
            ]
            if program == PIPE:
                pipe = program.index("|")
                expected.insert(0, (
                    "E010", 1, pipe + 1, "separate effects with spaces: 'uses io alloc'",
                    {"line": 1, "p": [pipe, pipe + 1], "old": "|", "new": " "},
                ))
            for exe in (args.qqc.resolve(), args.qq.resolve()):
                actual = check(exe, source)
                if actual != (int(bool(expected)), expected):
                    raise AssertionError((exe, program, actual))
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            check_callable_returns(exe, source)
            check_callable_type_recovery(exe, source)
            check_forward_contracts(exe, source)
    print("PASS forwarded-effect declaration and callable boundaries in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
