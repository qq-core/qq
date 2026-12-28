#!/usr/bin/env python3
"""Check the same two-worker manifest with the interpreter and verified Linux builds."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from apps.hash.fixtures import BLOCK, reference
from direct_host import direct_runner
from direct_linux import TARGETS
from test_verify_programs import OutputFile, Sample, verify, x64_pair
from verify_receipts import build_probe

ROOT = Path(__file__).resolve().parents[1]


def check_interpreter(qq, source, sample):
    command = [qq, "run", "-t", "interp", "--strict-borrows", source, "--", *sample.args]
    result = subprocess.run(command, cwd=sample.cwd, capture_output=True, timeout=30)
    if (result.returncode, result.stdout, result.stderr) != (sample.status, sample.stdout, sample.stderr):
        raise ValueError(f"strict interpreter exited {result.returncode} with {result.stdout!r} {result.stderr!r}")
    if {entry.name for entry in sample.cwd.iterdir()} != {"input", "output"}:
        raise ValueError("strict interpreter left unexpected directory entries")
    if (sample.cwd / "output").read_bytes() != sample.output.expected:
        raise ValueError("strict interpreter wrote a different manifest than the reference")


def check_verified_linux(qq, source, sample, work):
    probe = build_probe(qq, ROOT, work, os.environ, direct=direct_runner("x86_64-linux", ROOT) == ())
    for release in (False, True):
        for target in TARGETS:
            profile = "release" if release else "dev"
            detail = ""
            try:
                if target == "x86_64-linux":
                    _, selected, changed = x64_pair(qq, source, (sample,), probe, release)
                    if not selected:
                        raise ValueError("MIR selected no functions")
                    detail = f" direct and MIR ({selected} selected, distinct code={changed})"
                else:
                    verify(qq, source, target, samples=(sample,), probe=probe, release=release)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                raise RuntimeError(f"{target} {profile} worker manifest verification failed") from exc
            print(f"PASS {target} {profile}{detail} two-worker manifest and receipt replay")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--run-linux", action="store_true", help="also execute verified Linux builds")
    args = parser.parse_args()
    if args.run_linux and (missing := [target for target in TARGETS if direct_runner(target, ROOT) is None]):
        parser.error(f"missing Linux runners for {', '.join(missing)}")
    os.environ["QQ_STD"] = str(ROOT / "std")
    qq = args.qq.resolve()
    source = ROOT / "bench/apps/hash/hash.qq"
    with tempfile.TemporaryDirectory(prefix="qq-hash-workers-") as tmp:
        work = Path(tmp).resolve()
        fixture = work / "fixture"
        tree = fixture / "input"
        tree.mkdir(parents=True)
        (tree / "small").write_bytes(b"\x00\xff")
        (tree / "two-chunks").write_bytes(b"x" * BLOCK + b"\n")
        expected, _, _ = reference(tree)
        sample = Sample(("input", "output", "2", "--no-fsync"), cwd=fixture, output=OutputFile(expected))
        check_interpreter(qq, source, sample)
        print("Two strict interpreter workers match the manifest reference")
        if args.run_linux:
            check_verified_linux(qq, source, sample, work)


if __name__ == "__main__":
    main()
