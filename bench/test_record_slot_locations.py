#!/usr/bin/env python3
"""Check that record slot diagnostics start at the written slot."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MODEL = "struct Row: value uint, _state uint\nstruct Public: value uint\n"
PRIVATE = "'_state' is private to module 'model'"
DUPLICATE = "duplicate struct field '_state'"
EXCESS = "too many fields in literal for struct 'Public'"
MISMATCH = "type mismatch: expected 'uint', got 'str'"


def fixture(body, *errors):
    """A marker specifies the expected start of a diagnostic."""
    text = "import model\n" + body
    parts = text.split("@")
    assert len(parts) == len(errors) + 1
    locations = []
    prefix = parts[0]
    for part, diagnostics in zip(parts[1:], errors):
        line = prefix.count("\n") + 1
        col = len(prefix.rsplit("\n", 1)[-1].encode()) + 1
        locations.extend((code, line, col, msg) for code, msg in diagnostics)
        prefix += part
    return prefix, locations


CASES = {
    "private_group": fixture("""make() model.Row:
 model.Row{
  1,
  @(
   21+1
  )
 }
""", (("E113", PRIVATE),)),
    "duplicate_slot": fixture(
        "make() model.Row: model.Row{@_state=1, @(21+1)}\n",
        (("E113", PRIVATE),), (("E108", DUPLICATE), ("E113", PRIVATE)),
    ),
    "excess_slot": fixture("make() model.Public: model.Public{1, @(21+1)}\n", (("E115", EXCESS),)),
    "type_of_value": fixture("make() model.Public: .{(@\"no\")}\n", (("E116", MISMATCH),)),
    "valid_group": fixture("make() model.Public: .{(21+1)}\n"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    modes = (("ordinary", ()), ("cutover", ("--safety-cfg-cutover",)))
    problems = []
    with tempfile.TemporaryDirectory(prefix="qq-record-slot-") as td:
        folder = Path(td)
        (folder / "model.qq").write_text(MODEL, encoding="utf-8")
        for name, (text, expected) in CASES.items():
            source = folder / f"{name}.qq"
            source.write_text(text, encoding="utf-8")
            for label, exe in (("Stage 0", args.qqc.resolve()), ("Selfhost", args.qq.resolve())):
                for mode, flags in modes:
                    cmd = [exe, "check", "--json", "--no-cache", *flags, source.name]
                    result = subprocess.run(cmd, cwd=folder, env=env, capture_output=True, text=True, timeout=20)
                    context = f"{name} {label} {mode}"
                    try:
                        data = json.loads(result.stdout)
                        errors = [(e["code"], e["line"], e["col"], e["msg"]) for e in data.get("errors", [])]
                        files = {e["file"] for e in data.get("errors", [])}
                    except (ValueError, AttributeError, KeyError, TypeError):
                        problems.append(f"{context} expected JSON, got {result.stdout!r} {result.stderr!r}")
                        continue
                    if (result.returncode != bool(expected) or data.get("ok") != (not expected)
                            or errors != expected or files - {source.name} or result.stderr):
                        problems.append(f"{context} expected {expected}, got {result.returncode} {data} {result.stderr!r}")
    if problems:
        raise SystemExit("\n".join(problems))
    print(f"PASS {len(CASES)} record slot locations in both compilers and both check modes")


if __name__ == "__main__":
    main()
