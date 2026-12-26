#!/usr/bin/env python3
"""Run the Selfhost safety summary unit tests."""
import argparse
import os
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", required=True, type=Path)
    args = parser.parse_args()
    tests = sorted((ROOT / "selfhost/tests").glob("scfg_summary_*.qq"))
    if not tests:
        parser.error("No safety summary test files found")
    command = [args.qq.resolve(), "test", "-t", "interp", "--no-cache", *tests]
    sdk = dict(os.environ, QQ_STD=str(ROOT / "std"))
    return subprocess.run(command, cwd=ROOT, env=sdk, timeout=180).returncode


if __name__ == "__main__":
    raise SystemExit(main())
