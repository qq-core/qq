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

TYPE_BOUNDARIES = (
    "(OwnedFn() uses ..f)",
    "OwnedFn(OwnedFn() uses alloc, ..f)",
    "Wrap<OwnedFn() uses alloc, ..f>",
)


def check(exe: Path, source: Path) -> tuple[int, list[tuple]]:
    result = subprocess.run(
        [exe, "check", "--json", source.name],
        cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1"),
        capture_output=True, text=True, timeout=25, check=False,
    )
    assert result.stdout and not result.stderr, (exe, result)
    row = json.loads(result.stdout)
    assert row["ok"] == (result.returncode == 0), (exe, row)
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
        assert all(int(code[1:]) >= 100 for code, _ in expected[1]), expected
        actual = spelling(result, effects, body)
        assert actual == expected, (exe, result, effects, actual, expected)

    result = "OwnedFn() ?OwnedFn() uses io"
    body = "\n v=Vec<uint>{}\n v.push(7)\n 7"
    expected = spelling(f"({result})", "alloc, ..f", body)
    assert ("E116", f"type mismatch: expected '{result}', got 'uint'") in expected[1], expected
    assert spelling(result, "alloc, ..f", body) == expected, (exe, expected)

    source.write_text(
        "keep(f OwnedFn() uses io) OwnedFn() uses io: f\nmain() uint: 7\n",
        encoding="utf-8",
    )
    assert check(exe, source) == (0, []), exe

    for result in TYPE_BOUNDARIES:
        source.write_text(
            f"struct Wrap<T>: value T\nmake(f Fn() uses io) {result}: trap()\n",
            encoding="utf-8",
        )
        rc, errors = check(exe, source)
        assert rc == 1 and any(int(code[1:]) < 100 for code, *_ in errors), (exe, result, errors)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    if not __debug__:
        parser.error("This test requires Python assertions")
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
                assert actual == (int(bool(expected)), expected), (exe, program, actual)
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            check_callable_returns(exe, source)
    print("PASS forwarded-effect declaration and callable boundaries in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
