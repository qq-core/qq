#!/usr/bin/env python3
"""Check a complete manifest with two strict interpreter workers."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from apps.hash.fixtures import BLOCK, reference

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    source = ROOT / "bench/apps/hash/hash.qq"
    with tempfile.TemporaryDirectory(prefix="qq-hash-workers-") as tmp:
        work = Path(tmp).resolve()
        tree = work / "input"
        tree.mkdir()
        (tree / "small").write_bytes(b"\x00\xff")
        (tree / "two-chunks").write_bytes(b"x" * BLOCK + b"\n")
        expected, _, _ = reference(tree)
        output = work / "manifest"
        command = [args.qq.resolve(), "run", "-t", "interp", "--strict-borrows", source,
                   "--", tree, output, "2", "--no-fsync"]
        done = subprocess.run(command, cwd=work, env=settings, capture_output=True, text=True, timeout=30)
        if done.returncode:
            raise AssertionError(f"hash worker run exited {done.returncode}\n{done.stdout}{done.stderr}")
        if output.read_bytes() != expected:
            raise AssertionError("hash workers produced a different manifest than the reference")
    print("Two strict interpreter workers match the manifest reference")


if __name__ == "__main__":
    main()
