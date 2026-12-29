#!/usr/bin/env python3
"""Check guidance when a catch tail propagates a fallible void result."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
READ = "read(valid bool) uint!missing: if valid: 7 else: fail missing\n"
REPORT = "report(blocked bool) !reported: if blocked: fail reported\n"
MISSING = "catch arm must yield a value of type 'uint' or diverge"
HINT = ". On success, this expression yields no value. Add a final value or exit with 'return' or 'fail'"

DIRECT = READ + REPORT + """recover(blocked bool) uint!reported:
 value=read(false) !missing: {
  report(blocked)?
 }
 value
"""

PLAIN = READ + """report() {}
recover() uint:
 value=read(false) !missing: report()?
 value
"""

OPTIONAL = READ + """lookup(valid bool) ?void: none
recover(valid bool) ?uint:
 value=read(false) !missing: lookup(valid)?
 value
"""

DEFER = READ + REPORT + """recover() uint!reported:
 defer {
  value=read(false) !missing: report(false)?
  _=value
 }
 29
"""

REPAIR = DIRECT.replace("  report(blocked)?\n", "  report(blocked)?\n  29\n") + """direct(valid bool) uint!reported:
 read(valid) !missing: fail reported

main() uint:
 a=recover(false) !reported: 0
 b=recover(true) !reported: 19
 c=direct(true) !reported: 0
 d=direct(false) !reported: 23
 if a!=29 || b!=19 || c!=7 || d!=23: return 1
 0
"""

CASES = (
    ("propagate", DIRECT, [(5, 3, MISSING + HINT)]),
    ("plain_void", PLAIN, [(4, 30, MISSING)]),
    ("optional_void", OPTIONAL, [(4, 30, MISSING)]),
    ("defer", DEFER, [(5, 31, "'?' cannot exit a 'defer' block"), (5, 31, MISSING)]),
    ("repairs", REPAIR, []),
)


def run(tool, path, *args):
    return subprocess.run(
        [str(tool), *args, path.name], cwd=path.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1"),
        capture_output=True, text=True, timeout=25, check=False,
    )


def check(tool, root):
    for name, text, sites in CASES:
        path = root / f"{name}.qq"
        path.write_text(text, encoding="utf-8")
        expected = [("E116", path.name, line, col, msg) for line, col, msg in sites]
        for flags in ((), ("--safety-cfg-cutover",)):
            result = run(tool, path, "check", "--json", "--no-cache", *flags)
            if (result.returncode, result.stderr) != (int(bool(sites)), ""):
                raise AssertionError((tool, path, flags, result))
            report = json.loads(result.stdout)
            errors = [(e["code"], e["file"], e["line"], e["col"], e["msg"]) for e in report.get("errors", [])]
            if (report.get("ok"), errors) != (not sites, expected):
                raise AssertionError((tool, path, flags, report, expected))
            if flags and not sites:
                cutover = report.get("safety_cfg_cutover", {})
                if (cutover.get("complete"), cutover.get("fns_failed")) != (True, 0):
                    raise AssertionError((tool, path, cutover))
        if name == "repairs":
            result = run(tool, path, "run", "-t", "interp")
            if (result.returncode, result.stdout, result.stderr) != (0, "", ""):
                raise AssertionError((tool, path, result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-catch-void-") as directory:
        for tool in (args.qqc, args.qq):
            check(tool.resolve(), Path(directory))
    print("PASS catch void diagnostic, unchanged controls and repairs in both compilers")
