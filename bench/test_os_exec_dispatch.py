#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check that only stderr execution links the redirect hook."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

SOURCE = '''import std/os

main() int uses io alloc: os.{method}(["qq"])
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--std", type=Path)
    args = parser.parse_args()
    settings = dict(os.environ, QQ_NO_CACHE="1")
    if args.std is not None:
        settings["QQ_STD"] = str(args.std.resolve())
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        for method in ("exec", "exec_stderr"):
            src = work / f"{method}.qq"
            out = work / method
            src.write_text(SOURCE.format(method=method), encoding="ascii")
            subprocess.run([args.qq.resolve(), "build", "--release", "--profile", "--verify-output",
                            "-t", "x86_64-linux", "-o", out, src], cwd=work, env=settings, check=True, timeout=60)
            found = b"os._run_proc_stderr\x00" in out.read_bytes()
            if found != (method == "exec_stderr"):
                raise SystemExit(f"os.{method} redirect hook present: {found}")
            print(f"PASS os.{method} redirect hook present: {found}")


if __name__ == "__main__":
    main()
