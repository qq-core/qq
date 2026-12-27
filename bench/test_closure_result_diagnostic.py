#!/usr/bin/env python3
"""Report missing closure results using positions from the source."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
HINT = "add an 'else' result or return a value after the 'if'"


def cases():
    for callback, prefix, effects in (
        ("Fn", "", ""),
        ("fn", "", ""),
        ("OwnedFn", "move ", " uses alloc"),
    ):
        header = f" cb {callback}(bool) uint={prefix}|yes| {{\n"
        source = f"main() uint{effects}:\n{header}  if yes: return 1\n }}\n cb(false)\n"
        repaired = source.replace("  if yes: return 1\n", "  if yes: return 1\n  0\n")
        col = header.index(prefix or "|") + 1
        yield source, repaired, "closure", (3, 3), (2, col)

    for name in ("choose", "__clos_1"):
        source = f"{name}(yes bool) uint:\n if yes: return 1\nmain() uint: {name}(false)\n"
        repaired = source.replace(" if yes: return 1\n", " if yes: return 1\n 0\n")
        yield source, repaired, f"function '{name}'", (2, 2), (1, 1)


def verify(compilers, folder):
    filename = "main.qq"
    source_file = folder / filename
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")

    def run(binary, *args):
        return subprocess.run([binary, *args, filename], cwd=folder, env=settings,
                              capture_output=True, text=True, timeout=20)

    for source, repaired, subject, (line, col), (sig_line, sig_col) in cases():
        source_file.write_text(source, encoding="utf-8")
        kind = "closure" if subject == "closure" else "function"
        message = f"{subject} must return a value on all paths ({HINT})"
        reason = f"result required by this {kind}"
        for exe in compilers:
            result = run(exe, "check", "--json")
            assert result.returncode == 1 and not result.stderr, (exe, source, result)
            row = json.loads(result.stdout)
            assert row["ok"] is False, row
            error, = row["errors"]
            error.pop("level", None)
            assert error == {"code": "E116", "file": filename, "line": line, "col": col, "msg": message,
                             "origin": {"file": filename, "line": sig_line, "col": sig_col,
                                        "reason": reason, "chain": []}}, (exe, source, error)
        source_file.write_text(repaired, encoding="utf-8")
        for exe in compilers:
            result = run(exe, "run", "-t", "interp")
            assert (result.returncode, result.stdout, result.stderr) == (0, "", ""), (exe, repaired, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-closure-result-") as folder:
        verify((args.qqc.resolve(), args.qq.resolve()), Path(folder))
    print("PASS missing results for closures and named functions in both compilers")


if __name__ == "__main__":
    main()
