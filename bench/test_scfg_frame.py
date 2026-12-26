#!/usr/bin/env python3
"""Verify the Selfhost compiler's storage choices for array views and method receivers."""
import argparse
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", required=True, type=Path)
    qq = parser.parse_args().qq.resolve()
    env = dict(os.environ, QQ_STD=str(ROOT / "std"))
    process = subprocess.run(
        [qq, "test", "--no-cache", "-t", "native", "--json", "selfhost/tests/scfg_frame.qq"],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=180,
    )
    report = json.loads(process.stdout)
    assert report["total"] == report["passed"] == 2 and report["failed"] == 0, report
    print("SCFG frame storage passed both tests")


if __name__ == "__main__":
    main()
