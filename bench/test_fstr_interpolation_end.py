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

DIAGNOSTICS = {
    "second_line": ('1\n2', 3, 1, "E010", MESSAGE),
    "indented_line": ('1\n 2', 3, 2, "E010", MESSAGE),
    "format_suffix": ('1\n2:02x', 3, 1, "E010", MESSAGE),
    "same_line": ('1 2', 2, 17, "E010", MESSAGE),
    "reflected": ('(if uint.is_int {true} else {false}):.2f', 2, 32, "E116",
                  "format ':.2f' requires float type, got 'bool'"),
    "comment_spec": ('true // :x }\n :0003x', 2, 15, "E116", "format ':0003x' requires integer type, got 'bool'"),
}


VALID = r'''pick(missing bool) uint !absent|bad:
 if missing: fail absent
 fail bad
main() uses alloc:
 use math = f"{(1
 + 2):02x}"
 assert(math.as_str() == "03")
 use decimal = f"{31 // :x
 }"
 assert(decimal.as_str() == "31")
 use commented = f"{(\"a\".len // } " match ( :x
 + r"b\".len):02x}"
 assert(commented.as_str() == "03")
 use nested = f"{f"{"//"}"} {f\"{\"a://b\"}\"}"
 assert(nested.as_str() == "// a://b")
 use slashes = f"{f\"{"\\".len+"\\".len}\"}"
 assert(slashes.as_str() == "2")
 use quoted = f"{f\"{"1\" == \"1"}\"} {f\"{"a\" + \"b"}\"}"
 assert(quoted.as_str() == "1\" == \"1 a\" + \"b")
 use separate = f"{f\"{"a\"b".len + "\\".len}\"}"
 assert(separate.as_str() == "4")
 use raw = f"{f\"{10*r"ab\".len+r\"ab\\".len}\"}"
 assert(raw.as_str() == "33")
 flag = true
 x = 5
 y = 6
 use branch = f"{if flag:x else:y // } match :x
 :02x}"
 assert(branch.as_str() == "05")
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
            for name, (inner, line, col, code, message) in DIAGNOSTICS.items():
                path = cwd / f"{name}.qq"
                path.write_text(f'main() uses alloc:\n use out = f"{{{inner}}}"\n', encoding="utf-8")
                result = subprocess.run(
                    [tool, "check", "--json", "--no-cache", path.name],
                    cwd=cwd, env=env, capture_output=True, text=True, timeout=20,
                )
                if result.returncode != 1 or result.stderr:
                    raise AssertionError((tool, name, result))
                row = json.loads(result.stdout)
                actual = [(e["code"], e["file"], e["line"], e["col"], e["msg"]) for e in row["errors"]]
                if row["ok"] is not False or actual != [(code, path.name, line, col, message)]:
                    raise AssertionError((tool, name, row))
            path = cwd / "layout.qq"
            path.write_text(VALID, encoding="utf-8")
            result = subprocess.run(
                [tool, "run", "-t", "interp", path.name],
                cwd=cwd, env=env, capture_output=True, text=True, timeout=20,
            )
            if result.returncode or result.stdout or result.stderr:
                raise AssertionError((tool, result))
    print("PASS interpolation end diagnostics and multiline controls in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
