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


ASSIGNMENTS = (
    ("nested", "d=0\n if yes: d=n", (4, 10), (3, 2)),
    ("prior_read", "d=0\n read(d)\n d=n", (5, 2), (3, 2)),
    ("later_read", "d=0\n if yes: d=n\n read(d)", (4, 10), (3, 2)),
    ("sibling_read", "d=0\n if yes: d=n\n else: read(d)", (4, 10), (3, 2)),
    ("prior_write", "d=0\n d=1\n d=n", (5, 2), (3, 2)),
    ("popped_shadow", "d=0\n if yes: { d uint=0; read(d) }\n d=n", (5, 2), (3, 2)),
    ("explicit_shadow", "d=0\n if yes:\n  d uint=0\n  d=n", (6, 3), None),
    ("nonzero", "d=3\n d=n", (4, 2), None),
    ("compound", "d=0\n if yes: d+=n", (4, 10), None),
    ("proven_result", "d=0\n if yes: d=n&255\n read(d)", None, None),
)


def check_assignment_origins(scratch, tools, env):
    reason = "local inferred as 'uint' from this zero initializer"
    mismatch = "type mismatch: expected 'uint', got 'int' (check 'n >= 0' before 'n as uint')"
    for name, body, site, declaration in ASSIGNMENTS:
        file = scratch / f"assign_{name}.qq"
        source = f"read(_ uint) {{}}\nprobe(n int, yes bool):\n {body}\nmain() {{}}\n"
        file.write_text(source, encoding="utf-8")
        for exe in tools:
            result = invoke(exe, ["check", "--json", "--no-cache", "--fix", "--dry-run"], file, env)
            expected = {"ok": site is None}
            if site is not None:
                line, col = site
                row = {"level": "error", "code": "E116", "file": file.name, "line": line, "col": col, "msg": mismatch}
                if declaration is not None:
                    row["origin"] = {"file": file.name, "line": declaration[0], "col": declaration[1],
                                     "reason": reason, "chain": []}
                expected["errors"] = [row]
            assert result.returncode == int(site is not None) and json.loads(result.stdout) == expected, (exe, name, result)
            if name == "nested":
                terminal = invoke(exe, ["check", "--no-cache"], file, env)
                assert f"{file.name}:3:2: note: {reason}" in terminal.stderr, (exe, terminal)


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

        check_assignment_origins(Path(scratch), (args.qqc.resolve(), args.qq.resolve()), env)

    if failures:
        raise SystemExit("\n".join(failures))
    print(f"PASS {len(cases)} refinement and {len(ASSIGNMENTS)} assignment cases in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
