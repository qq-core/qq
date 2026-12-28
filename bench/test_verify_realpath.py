#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Replay direct Linux receipts for path resolution and check the emitted programs."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner
from direct_linux import TARGETS
from verify_receipts import build_probe, replay_receipt

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """\
main() int uses io alloc:
 use resolved=fs.real_path(os.argv(1)) !_: return 2
 io.println(resolved.as_str())
 0
"""


def path_cases(root):
    parent = root / "target dir"
    nested = parent / "nested"
    nested.mkdir(parents=True)
    sample = nested / "input file"
    sample.touch()
    (root / "relative link").symlink_to(nested.relative_to(root))
    (root / "absolute link").symlink_to(sample)
    (root / "chain").symlink_to("relative link/../nested/input file")
    (root / "dangling").symlink_to("relative link/missing")
    return (
        (".", root),
        ("relative link/input file", sample),
        ("absolute link", sample),
        ("chain", sample),
        ("relative link/..", parent),
        ("missing", None),
        ("dangling", None),
    )


def check_paths(runner, binary, directory, cases):
    for path, expected in cases:
        completed = subprocess.run([*runner, binary, path], cwd=directory, capture_output=True, timeout=15)
        actual = completed.returncode, completed.stdout, completed.stderr
        wanted = (2, b"", b"") if expected is None else (0, os.fsencode(expected) + b"\n", b"")
        if actual != wanted:
            raise ValueError(f"{binary.name} resolving {path!r} returned {actual!r}, expected {wanted!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    runners = {target: direct_runner(target, ROOT) for target in TARGETS}
    missing = [target for target, runner in runners.items() if runner is None]
    if missing:
        parser.error(f"execution is required on {', '.join(missing)}")
    qq = args.qq.resolve()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-verify-realpath-") as tmp:
        work = Path(tmp).resolve()
        directory = work / "path cases"
        cases = path_cases(directory)
        source = work / "realpath.qq"
        source.write_text(SOURCE, encoding="utf-8")
        probe = build_probe(qq, ROOT, work, settings, direct=runners["x86_64-linux"] == ())
        for target, runner in runners.items():
            for release in (False, True):
                profile = "release" if release else "dev"
                binary = work / f"{target}-{profile}"
                replay_receipt(qq, probe, target, source, binary, settings, release=release, cwd=ROOT)
                check_paths(runner, binary, directory, cases)
                print(f"PASS {target} {profile} real_path receipt and {len(cases)} executions", flush=True)


if __name__ == "__main__":
    main()
