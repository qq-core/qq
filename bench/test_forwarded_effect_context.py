#!/usr/bin/env python3
"""Check recovery from forwarded effects on signatures without a body."""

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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    clean = re.sub(r"\.\. ?cb ", "", SIGNATURES)
    with tempfile.TemporaryDirectory(prefix="qq-forwarded-effect-context-") as tmp:
        source = Path(tmp) / "headers.qq"
        for program in (SIGNATURES, BRACED, PIPE, clean):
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
    print("PASS forwarded-effect signature diagnostics in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
