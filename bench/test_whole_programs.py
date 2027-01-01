#!/usr/bin/env python3
"""Check the whole-program benchmarks using the compiler selected for CI."""

import argparse
import os
from pathlib import Path
import subprocess
import sys

from apps import run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=Path(run.ROOT) / "bin/qq")
    args = parser.parse_args()
    qq = args.qq.resolve(strict=True)
    env = dict(os.environ, QQ_BIN=str(qq), QQ_STD=str(Path(run.ROOT) / "std"))
    for paths in run.source_paths(run.TASKS).values():
        run.check_app(qq, paths["qq"], env)
    subprocess.run([sys.executable, run.HERE / "test_whole_program_comparison.py"],
                   cwd=run.ROOT, env=env, check=True)


if __name__ == "__main__":
    main()
