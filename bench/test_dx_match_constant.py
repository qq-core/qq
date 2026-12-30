#!/usr/bin/env python3
"""Reject unresolved constant patterns and keep valid match arms working."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
LIB = '_LIMIT = 5\nVALUE = 41\nNEG = -1\nLIMIT = 255 + 1\nLABEL = "go"\n'
VALID = """import choices
import choices: VALUE, LABEL
LOCAL = 3

enum Mode: ready done

read(x str) uint: match x { LABEL: 7, _: 8 }
number(x uint) uint: match x { LOCAL|VALUE: 11, _: 13 }
qualified(x uint) uint: match x { choices.VALUE: 14, _: 15 }
signed(x i8) uint: match x { -128|127: 18, _: 19 }
wide(x uint) uint: match x { 18446744073709551615: 20, _: 21 }
variant(x Mode) uint: match x { Mode.ready: 16, .done: 17 }

main() uint:
 if read("go") != 7 || read("no") != 8: return 1
 if number(3) != 11 || number(41) != 11 || number(99) != 13: return 2
 if qualified(41) != 14 || qualified(9) != 15: return 3
 if variant(.ready) != 16 || variant(.done) != 17: return 4
 if signed(-128) != 18 || signed(127) != 18 || signed(0) != 19: return 5
 if wide(18446744073709551615) != 20 || wide(0) != 21: return 6
 0
"""
BYTE_KEYS = """const LABEL str = "go"
const READY = true
by_array(x byte[2]) uint: match x { LABEL|"up": 1, _: 0 }
by_slice(x []byte) uint: match x { LABEL|"up": 1, _: 0 }
by_bytes(x bytes) uint: match x { LABEL|"up": 1, _: 0 }
by_bool(x bool) uint: match x { READY: 1, _: 0 }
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
    ("integer-bool", "f(x bool) uint: match x { 1: 12, _: 13 }\n",
     1, "1:", "E116", "integer pattern requires integer or byte scrutinee"),
    ("char-bool", "f(x bool) uint: match x { 'a': 12, _: 13 }\n",
     1, "'a'", "E116", "integer pattern requires integer or byte scrutinee"),
    ("string-slice", 'f(x []uint) uint: match x { "a": 12, _: 13 }\n',
     1, '"a"', "E116", "string pattern requires str, bytes, or a byte array or slice"),
    ("string-pointer", 'f(x *byte) uint: match x { "a": 12, _: 13 }\n',
     1, '"a"', "E116", "string pattern requires str, bytes, or a byte array or slice"),
    ("bool-constant", "const K = true\nf(x uint) uint: match x { K: 12, _: 13 }\n",
     2, "K", "E116", "constant 'K' cannot match 'uint'"),
    ("bool-or", "const READY = true\nf(x bool) uint: match x { READY|1: 12, _: 13 }\n",
     2, "READY", "E116", "integer pattern requires integer or byte scrutinee"),
    ("negative", "f(x uint) uint: match x { -1: 1, _: 0 }\n",
     1, "-1", "E116", "integer literal -1 out of range for 'uint'"),
    ("positive", "f(x int) uint: match x { 18446744073709551615: 1, _: 0 }\n",
     1, "18446744073709551615", "E116", "integer literal 18446744073709551615 out of range for 'int'"),
    ("byte", "f(x byte) uint: match x { 3|256: 1, _: 0 }\n",
     1, "3|256", "E116", "integer literal 256 out of range for 'byte'"),
    ("narrow-point", "f(n i8) uint: match n { 255: 1, -1: 2, _: 3 }\n",
     1, "255", "E116", "integer literal 255 out of range for 'i8'"),
    ("narrow-name", "const HIGH uint=255\nf(n i8) uint: match n { HIGH: 1, _: 2 }\n",
     2, "HIGH", "E116", "integer constant 'HIGH' (255) out of range for 'i8'"),
    ("signed", "const N int = -129\nf(x i8) uint: match x { N: 1, _: 0 }\n",
     2, "N", "E116", "integer constant 'N' (-129) out of range for 'i8'"),
    ("unsigned", "const N uint = 18446744073709551615\nf(x int) uint: match x { N: 1, _: 0 }\n",
     2, "N", "E116", "integer constant 'N' (18446744073709551615) out of range for 'int'"),
    ("qualified", "import choices\nf(x byte) uint: match x { choices.LIMIT: 1, _: 0 }\n",
     2, "choices.LIMIT", "E116", "integer constant 'choices.LIMIT' (256) out of range for 'byte'"),
    ("imported", "import choices: NEG\nf(x uint) uint: match x { NEG: 1, _: 0 }\n",
     2, "NEG", "E116", "integer constant 'NEG' (-1) out of range for 'uint'"),
    ("overflow", "N = 18446744073709551615 + 1\nf(x uint) uint: match x { N: 1, _: 0 }\n",
     2, "N", "E116", "integer constant 'N' (overflow) out of range for 'uint'"),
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
        (root / "byte-keys.qq").write_text(BYTE_KEYS, encoding="utf-8")
        for exe in compilers:
            keys = run(exe, root, "check", "--json", "byte-keys.qq")
            if keys.returncode or keys.stderr or json.loads(keys.stdout)["ok"] is not True:
                raise AssertionError((exe, keys))
            valid = run(exe, root, "run", "-t", "interp", "valid.qq")
            if (valid.returncode, valid.stdout, valid.stderr) != (0, "", ""):
                raise AssertionError((exe, valid))
            for name, source, line, anchor, code, msg in BAD:
                path = root / (name + ".qq")
                path.write_text(source, encoding="utf-8")
                result = run(exe, root, "check", "--json", path.name)
                row = json.loads(result.stdout)
                case = (exe, name, result.returncode, row, result.stderr)
                if result.returncode != 1 or row["ok"] is not False or result.stderr:
                    raise AssertionError(case)
                col = source.splitlines()[line - 1].index(anchor) + 1
                errors = [(e["line"], e["col"], e["code"], e["msg"]) for e in row["errors"]]
                if errors != [(line, col, code, msg)]:
                    raise AssertionError(case)
    print("PASS constant and variant match diagnostics in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
