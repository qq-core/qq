#!/usr/bin/env python3
"""Exercise checker and overlay resets on partially populated state."""
import argparse
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
CASE = "selfhost/tests/check_reset.qq"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", required=True, type=Path)
    parser.add_argument("--qqc", required=True, type=Path)
    args = parser.parse_args()
    os.environ["QQ_STD"] = str(ROOT / "std")
    for label, compiler in (("Stage 0", args.qqc), ("Selfhost", args.qq)):
        cmd = [compiler.resolve(), "test", "--no-cache", "--json", "-t", "native", CASE]
        run = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=90)
        if run.returncode != 0:
            raise SystemExit(f"{label} reset regression failed\n{run.stdout}{run.stderr}")
        report = json.loads(run.stdout)
        cases = report["cases"]
        if (report["total"], report["passed"], report["failed"]) != (2, 2, 0) or len(cases) != 2:
            raise SystemExit(f"{label} incomplete reset regression results\n{run.stdout}")
        if any(c["file"] != CASE or c["ok"] is not True or c.get("skipped") for c in cases):
            raise SystemExit(f"{label} incomplete reset regression results\n{run.stdout}")
        print(f"{label} checker reset passed both cases")


if __name__ == "__main__":
    main()
