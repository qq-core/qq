#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise test driver options without relying on an installed compiler."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile

from seed_fixture import seed_copy

CI_SUITE = "both"
OPTIONS = ("-O0", "-O1", "-O2", "-O3", "-Os", "-Oz", "-g", "--debug", "--timings")


def check(exe, root, *, selfhost):
    def run(*args, code=0, timed=False):
        p = subprocess.run([exe, "test", *args], cwd=root, capture_output=True, text=True, timeout=60)
        if p.returncode != code:
            raise AssertionError(p)
        report = p.stderr
        if timed:
            match = re.search(r"(?m)^timings: test=\d+us\n\Z", report)
            if not match:
                raise AssertionError(p)
            report = report[:match.start()]
        if code == 1 and selfhost:
            if 'test "failing" (sample.qq:' not in report or "timings:" in report:
                raise AssertionError(p)
        elif report:
            raise AssertionError(p)
        return p.stdout

    help_text = run("--help").split("qq test ", 1)[1].split("[paths...]", 1)[0]
    missing = [flag for flag in OPTIONS if flag not in help_text]
    if missing:
        raise AssertionError((exe, missing, help_text))
    for flag in OPTIONS:
        # The same flag must work as a filter operand without being applied twice.
        summary = json.loads(run("-t", "interp", "--json", "-k", flag, "sample.qq", flag, timed=flag == "--timings"))
        if (summary["total"], summary["passed"]) != (1, 1):
            raise AssertionError((flag, summary))
    if "1 passed" not in run("-t", "interp", "-k", "--timings", "sample.qq"):
        raise AssertionError("filter operand changed the report")
    summary = json.loads(run("-t", "native", "-O0", "--debug", "--json", "-k", "failing", "sample.qq",
                             "--timings", code=1, timed=True))
    if (summary["total"], summary["failed"]) != (1, 1):
        raise AssertionError(summary)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--qqc", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="test_flags_") as tmp:
        root = Path(tmp)
        (root / "sample.qq").write_text("".join(f'test "{flag}": assert(true)\n' for flag in OPTIONS)
                                        + 'test "failing": assert(false)\n', encoding="utf-8")
        check(args.qq.resolve(), root, selfhost=True)
        check(seed_copy(root, args.qqc), root, selfhost=False)
    print("Test driver flags and timing reports passed")


if __name__ == "__main__":
    main()
