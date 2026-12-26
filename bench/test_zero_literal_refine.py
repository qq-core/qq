#!/usr/bin/env python3
"""Check integer literal refinement for a new zero local in both compilers."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
INT_MIN = -(1 << 63)
UINT_MAX = (1 << 64) - 1

VALID = (
    ("assign", "x=-1", "int", -1),
    ("add", "x+=-1", "int", -1),
    ("sub", "x-=-1", "int", 1),
    ("mul", "x*=-1", "int", 0),
    ("div", "x/=-1", "int", 0),
    ("signed_min", f"x={INT_MIN}", "int", INT_MIN),
    ("typed_peer", "x=int(-2)", "int", -2),
    ("negative_zero", "x=-0", "uint", 0),
    ("add_negative_zero", "x+=-0", "uint", 0),
    ("unsigned_max", f"x={UINT_MAX}", "uint", UINT_MAX),
)

INVALID = (
    ("explicit_unsigned", "x uint=0\n x=-1", -1),
    ("nonzero_start", "x=3\n x=-1", -1),
    ("prior_read", "x=0\n read(x)\n x=-1", -1),
    ("prior_write", "x=0\n x=1\n x=-1", -1),
    ("prior_shadow", "x=0\n if yes: { x uint=1; read(x) }\n x=-1", -1),
    ("nested_write", "x=0\n if yes: x=-1", -1),
    ("outside_signed_range", f"x=0\n x={INT_MIN - 1}", INT_MIN - 1),
    ("remainder", "x=0\n x%=-1", -1),
)


def valid_source(write, ty, value):
    return f"""same(actual,expected {ty}) uint: if actual==expected: 0 else: 1
main() uint:
 x=0
 {write}
 same(x,{value})
"""


def invalid_source(body):
    return f"""read(n uint) {{}}
probe(yes bool):
 {body}
main() {{}}
"""


def invoke(exe, command, file, env):
    return subprocess.run(
        [str(exe), *command, file.name], cwd=file.parent, env=env,
        capture_output=True, text=True, timeout=30,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    env = dict(os.environ, QQ_STD=str(args.std.resolve()), QQ_NO_CACHE="1")
    failures = []
    cases = [
        (name, valid_source(write, ty, value), None)
        for name, write, ty, value in VALID
    ] + [(name, invalid_source(body), negative) for name, body, negative in INVALID]

    with tempfile.TemporaryDirectory(prefix="qq-zero-literal-") as scratch:
        for name, source, negative in cases:
            file = Path(scratch) / f"{name}.qq"
            file.write_text(source, encoding="utf-8")
            for label, exe in (("Stage 0", args.qqc.resolve()), ("Selfhost", args.qq.resolve())):
                result = invoke(exe, ["check", "--json"], file, env)
                try:
                    errors = [(e["code"], e["msg"]) for e in json.loads(result.stdout).get("errors", [])]
                except (ValueError, AttributeError, KeyError, TypeError):
                    failures.append(f"{label} {name} invalid JSON: {result.stdout!r} {result.stderr!r}")
                    continue
                if negative is not None:
                    expected = [("E116", f"integer literal {negative} out of range for 'uint'")]
                    if result.returncode != 1 or errors != expected:
                        failures.append(f"{label} {name} expected {expected}, got {result.returncode} {errors}")
                elif result.returncode or errors:
                    failures.append(f"{label} {name} expected a successful check, got {result.returncode} {errors}")
                else:
                    ran = invoke(exe, ["run", "-t", "interp"], file, env)
                    if ran.returncode:
                        failures.append(f"{label} {name} expected exit 0, got {ran.returncode} {ran.stdout!r} {ran.stderr!r}")

    if failures:
        raise SystemExit("\n".join(failures))
    print(f"PASS {len(cases)} integer literal refinement cases in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
