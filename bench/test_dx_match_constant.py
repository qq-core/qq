#!/usr/bin/env python3
"""Reject unresolved constant patterns and keep valid match arms working."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
LIB = '_LIMIT = 5\nVALUE = 41\nLABEL = "go"\n'
VALID = """import choices
import choices: VALUE, LABEL
LOCAL = 3

enum Mode: ready done

read(x str) uint: match x { LABEL: 7, _: 8 }
number(x uint) uint: match x { LOCAL|VALUE: 11, _: 13 }
qualified(x uint) uint: match x { choices.VALUE: 14, _: 15 }
variant(x Mode) uint: match x { Mode.ready: 16, .done: 17 }

main() uint:
 if read("go") != 7 || read("no") != 8: return 1
 if number(3) != 11 || number(41) != 11 || number(99) != 13: return 2
 if qualified(41) != 14 || qualified(9) != 15: return 3
 if variant(.ready) != 16 || variant(.done) != 17: return 4
 0
"""
BAD = (
    ("typo", "LIMIT = 7\nf(x uint) uint: match x { LIMTI: 12, _: 13 }\n",
     2, "LIMTI", "E107", "unknown constant 'LIMTI' in match pattern"),
    ("local", "f(x uint) uint:\n limit = 7\n match x { limit: 12, _: 13 }\n",
     3, "limit", "E107", "unknown constant 'limit' in match pattern"),
    ("or", "LIMIT = 7\nf(x uint) uint:\n match x:\n  LIMIT|LIMTI: 12\n  _: 13\n",
     4, "LIMIT", "E107", "unknown constant 'LIMTI' in match pattern"),
    ("string-constant", 'const K="x"\nf(x uint) uint: match x {K: 1,_: 0}\n',
     2, "K", "E116", "string constant 'K' cannot match 'uint'"),
    ("integer-constant", "const K=1\nf(x str) uint: match x {K: 1,_: 0}\n",
     2, "K", "E116", "non-string constant 'K' cannot match 'str'"),
    ("qualified-variant", "enum Mode: ready done\nf(x uint) uint: match x { Mode.ready: 11, _: 12 }\n",
     2, "Mode.ready", "E107", "variant pattern 'Mode.ready' cannot match 'uint'"),
    ("private", "import choices\nf(x uint) uint: match x { choices._LIMIT: 11, _: 12 }\n",
     2, "choices._LIMIT", "E113", "'_LIMIT' is private to module 'choices'"),
    ("variant", "enum Mode: ready done\nf(x Mode) uint: match x { .typo: 12, _: 13 }\n",
     2, ".typo", "E107", "unknown enum variant 'typo'"),
    ("scrutinee", "f() uint: match missing { LIMTI: 12, _: 13 }\n",
     1, "missing", "E108", "undefined identifier 'missing'"),
)


def run(exe: Path, directory: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [exe, *args], cwd=directory,
        env=dict(os.environ, QQ_STD=os.environ.get("QQ_STD", str(ROOT / "std")), QQ_NO_CACHE="1"),
        capture_output=True, text=True, timeout=25, check=False,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    compilers = (args.qqc.resolve(), args.qq.resolve())
    with tempfile.TemporaryDirectory(prefix="qq-match-constant-") as raw:
        root = Path(raw)
        (root / "choices.qq").write_text(LIB, encoding="utf-8")
        (root / "valid.qq").write_text(VALID, encoding="utf-8")
        for exe in compilers:
            valid = run(exe, root, "run", "-t", "interp", "valid.qq")
            assert (valid.returncode, valid.stdout, valid.stderr) == (0, "", ""), (exe, valid)
            for name, source, line, anchor, code, msg in BAD:
                path = root / (name + ".qq")
                path.write_text(source, encoding="utf-8")
                result = run(exe, root, "check", "--json", path.name)
                row = json.loads(result.stdout)
                case = (exe, name, result.returncode, row, result.stderr)
                assert result.returncode == 1 and row["ok"] is False, case
                col = source.splitlines()[line - 1].index(anchor) + 1
                errors = [(e["line"], e["col"], e["code"], e["msg"]) for e in row["errors"]]
                assert errors == [(line, col, code, msg)], case
    print("PASS constant and variant match diagnostics in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
