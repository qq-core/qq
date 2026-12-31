#!/usr/bin/env python3
"""Check slab reclamation and nested worker handoff on direct Linux targets."""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

from direct_host import direct_runner, require_output
from direct_linux import ROOT, TARGETS, check_release

CASE = ROOT / "tests/qq/linux_slab.qq"


def limit_heap():
    import resource
    cap = 40 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))


def exercise(command, target, folder):
    args = ["--check-reuse"] if target in ("x86_64-linux", "aarch64-linux") else []
    # The host address limit applies to a native process. QEMU also maps its
    # executable, translation cache and guest address space into that limit.
    native = len(command) == 1 and sys.platform == "linux"
    result = subprocess.run(
        [*command, *args], cwd=folder, capture_output=True, timeout=30,
        preexec_fn=limit_heap if native else None,
    )
    require_output(target, result.returncode, result.stdout, result.stderr, b"ok\n")


def check(qq, target, out, references):
    built = subprocess.run(
        [qq, "build", "--release", "--verify-output", "--receipt", "-", "-t", target, "-o", out, CASE],
        cwd=ROOT, check=True, stdout=subprocess.PIPE, timeout=30,
    )
    check_release(built.stdout, out, target, CASE, references)
    runner = direct_runner(target, ROOT)
    if runner is None:
        print(f"{target} compiled, no runner")
        return
    exercise([*runner, out], target, ROOT)
    print(f"{target} passed")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--qq", default=ROOT / "bin/qq", type=Path)
    qq = ap.parse_args().qq.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        references = {}
        for target in TARGETS:
            check(qq, target, Path(tmp) / target, references)


if __name__ == "__main__":
    main()
