#!/usr/bin/env python3
"""Check slab reclamation and nested worker handoff on direct Linux targets."""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

from direct_host import direct_runner, early_status, require_output
from direct_linux import ROOT, TARGETS, check_release, programs, started, wait_ready

CASE = ROOT / "tests/qq/linux_slab.qq"
SLAB_TARGETS = ("x86_64-linux", "aarch64-linux")


def limit_heap():
    import resource
    cap = 40 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))


def exercise(command, target, folder):
    args = ["--check-reuse"] if target in SLAB_TARGETS else []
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


def single_maps(qq, directory, target):
    if sys.platform != "linux" or direct_runner(target, ROOT) is None:
        return
    command, = programs(qq, directory, ["linux_maps"], targets=(target,))
    exercise_maps(command, target, directory)
    if len(command) > 1:
        print(f"{target} single-thread mappings passed under emulation")
    else:
        print(f"{target} single-thread mapping limits passed")


def exercise_maps(command, target, folder):
    # The changing address limit measures retention only on native slab targets.
    # Other runners still check ownership, contents and each of the seven gates.
    if len(command) > 1 or sys.platform != "linux" or target not in SLAB_TARGETS:
        result = subprocess.run(command, cwd=folder, input=b"x" * 7, capture_output=True, timeout=30)
        require_output(target, result.returncode, result.stdout, result.stderr, b"READY\n" * 7 + b"ok\n")
        return

    import resource

    with started(command, cwd=folder, stdin=subprocess.PIPE, stderr=subprocess.PIPE) as child:
        soft, hard = resource.prlimit(child.pid, resource.RLIMIT_AS)

        def size():
            pages = Path(f"/proc/{child.pid}/statm").read_text().split()[0]
            return int(pages) * resource.getpagesize()

        def advance(limit, released=None):
            resource.prlimit(child.pid, resource.RLIMIT_AS, (limit, hard))
            child.stdin.write(b"x")
            child.stdin.flush()
            try:
                wait_ready(child.stdout)
            except RuntimeError as error:
                if early_status(child) is None:
                    raise
                raise child.early_exit(error) from error
            if released:
                excess = size() - base
                if excess:
                    raise RuntimeError(f"{released} left {excess} mapped bytes")

        base = size()
        cap = base + 512 * 1024
        advance(soft, "above-cap free")
        advance(soft)
        advance(cap, "limited growth and free")
        advance(soft)
        # With no new address space, only a hit can satisfy the request.
        # A finite inherited limit disables retention from the start.
        advance(base if soft == resource.RLIM_INFINITY else cap, "limited free after zero fill")
        advance(soft)
        resource.prlimit(child.pid, resource.RLIMIT_AS, (cap, hard))
        out, err = child.communicate(b"x", timeout=10)
        require_output("single-thread mappings", child.returncode, out, err, b"ok\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--qq", default=ROOT / "bin/qq", type=Path)
    qq = ap.parse_args().qq.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        single = Path(tmp) / "single"
        single.mkdir()
        for target in SLAB_TARGETS:
            single_maps(qq, single, target)
        references = {}
        for target in TARGETS:
            check(qq, target, Path(tmp) / target, references)


if __name__ == "__main__":
    main()
