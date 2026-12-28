#!/usr/bin/env python3
"""Check native C11 coverage above the generated C split threshold."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
GROUPS = 60
LEAVES = 16
STEPS = 23


def write_fixture(root):
    modules = [f"coverage_group_{i}" for i in range(GROUPS)]
    for i, module in enumerate(modules):
        lines = []
        checks = ["pub exercise() bool:"]
        for leaf in range(LEAVES):
            value = i * LEAVES + leaf
            lines.extend((f"leaf_{leaf}(x uint) uint:", f" v=x+{value}"))
            for step in range(STEPS):
                lines.append(f" v=(v^{step})&65535")
                value ^= step
            lines.append(" v")
            checks.append(f" if leaf_{leaf}(0)!={value}: return false")
        (root / f"{module}.qq").write_text("\n".join([*lines, *checks, " true", ""]))
    source = root / "main.qq"
    lines = [f"import {module}" for module in modules]
    lines.append('test "large coverage program":')
    lines.extend(f" assert({module}.exercise())" for module in modules)
    source.write_text("\n".join(lines) + "\n")
    return source.name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    options = dict(os.environ, QQ_STD=str(args.std.resolve()), QQ_NO_CACHE="1", QQ_CLANG_JOBS="2")
    with tempfile.TemporaryDirectory(prefix="qq-coverage-c11-") as folder:
        root = Path(folder)
        source = write_fixture(root)
        process = subprocess.run(
            [args.qq.resolve(), "test", "-t", "native", "-O0", "--coverage", "--json", source],
            cwd=root, env=options, capture_output=True, text=True, timeout=90,
        )
    if process.returncode or process.stderr:
        raise AssertionError(process)
    report = json.loads(process.stdout)
    if (report["passed"], report["failed"], report["total"]) != (1, 0, 1):
        raise AssertionError(report)
    coverage = report["coverage"]
    if coverage["complete"] is not True or coverage["target"] != "native":
        raise AssertionError(coverage)
    functions = coverage["by_kind"]["function"]
    expected = GROUPS * (LEAVES + 1)
    if (functions["hit"], functions["total"]) != (expected, expected):
        raise AssertionError(functions)
    print(f"PASS all {expected} function counters in the large C11 test")


if __name__ == "__main__":
    main()
