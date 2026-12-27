#!/usr/bin/env python3
"""Require each f-string interpolation to consume its full expression."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MESSAGE = "unexpected trailing tokens in f-string interpolation"

TRAILING = {
    "second_line": ('1\n2', 3, 1),
    "indented_line": ('1\n 2', 3, 2),
    "format_suffix": ('1\n2:02x', 3, 1),
    "same_line": ('1 2', 2, 17),
}

VALID = '''pick(missing bool) uint !absent|bad:
 if missing: fail absent
 fail bad
main() uses alloc:
 use math = f"{(1
 + 2):02x}"
 assert(math.as_str() == "03")
 use chosen = f"{match true:
  true: 4
  _: 5}"
 assert(chosen.as_str() == "4")
 use compact = f"{pick(true) !absent|bad:6}"
 assert(compact.as_str() == "6")
 use indented = f"{pick(false) !absent|bad:
  7}"
 assert(indented.as_str() == "7")
'''


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-interpolation-end-") as raw:
        cwd = Path(raw)
        for tool in (args.qqc.resolve(), args.qq.resolve()):
            for name, (inner, line, col) in TRAILING.items():
                path = cwd / f"{name}.qq"
                path.write_text(f'main() uses alloc:\n use out = f"{{{inner}}}"\n', encoding="utf-8")
                result = subprocess.run(
                    [tool, "check", "--json", "--no-cache", path.name],
                    cwd=cwd, env=env, capture_output=True, text=True, timeout=20,
                )
                assert result.returncode == 1 and not result.stderr, (tool, name, result)
                row = json.loads(result.stdout)
                actual = [(e["code"], e["file"], e["line"], e["col"], e["msg"]) for e in row["errors"]]
                assert row["ok"] is False and actual == [("E010", path.name, line, col, MESSAGE)], (tool, row)
            path = cwd / "layout.qq"
            path.write_text(VALID, encoding="utf-8")
            result = subprocess.run(
                [tool, "run", "-t", "interp", path.name],
                cwd=cwd, env=env, capture_output=True, text=True, timeout=20,
            )
            assert result.returncode == 0 and not result.stdout and not result.stderr, (tool, result)
    print("PASS interpolation end diagnostics and multiline controls in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
