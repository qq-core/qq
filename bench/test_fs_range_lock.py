#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise public byte-range locks across independent processes."""

import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

import test_fs_file_lock as locks
from test_host_abi import ABIS, image_abi

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tests/qq/fs_range_lock.qq"
TARGETS = ("native", "x86_64-linux", "aarch64-linux", "riscv64-linux", "aarch64",
           "x86_64-windows", "interp", "wasm32-wasi")


def run(prefix, mode, work, settings):
    with locks.child(prefix, mode, work, settings) as proc:
        locks.complete(proc, mode, work, expected=b"")


def contention(prefix, work, settings, mode):
    work.mkdir()
    (work / "data").write_bytes(b"x")
    action = f"hold-{mode}"
    with locks.child(prefix, action, work, settings, control=True) as holder:
        locks.live_until_marker(holder, action, "held", work)
        probe = "against-shared" if mode == "shared" else "against-exclusive"
        run(prefix, probe, work, settings)
        locks.send_control(holder, b"r", close=mode == "exclusive")
        if mode != "exclusive":
            locks.live_until_marker(holder, action, "released", work)
            run(prefix, "reacquire", work, settings)
            locks.send_control(holder, b"r")
        locks.complete(holder, action, work, expected=b"")
    run(prefix, "reacquire", work, settings)
    if (work / "data").read_bytes() != b"x":
        raise AssertionError("locking changed the file")


def runner(target, wine):
    if target == "native":
        return ()
    if target == "wasm32-wasi":
        wasmtime = shutil.which("wasmtime")
        return (wasmtime, "run", "--dir=.") if wasmtime else None
    return locks.runner(target, wine)


def interpreter_locks(compiler):
    abi = image_abi(Path(compiler))
    return abi == (0, 0x20000) or any(abi == ABIS[t] for t in TARGETS if t.endswith("-linux") or t == "aarch64")


def exercise_locks(command, target, work, settings=None):
    (work / "data").write_bytes(b"x")
    if target == "wasm32-wasi" or (target == "interp" and not interpreter_locks(command[0])):
        run(command, "fallback", work, settings)
        return
    run(command, "interp" if target == "interp" else "validate", work, settings)
    modes = ["shared", "exclusive"]
    if target.endswith("-linux") or target == "aarch64" or (
            target in ("native", "interp") and platform.system() in ("Linux", "Darwin")):
        modes.append("posix-close")
    for mode in modes:
        contention(command, work / mode, settings, mode)


def exercise(compiler, target, prefix, work, settings, stage0):
    if target == "interp":
        flags = [] if stage0 else ["--strict-borrows"]
        command = [compiler, "run", "-t", target, *flags, str(SOURCE), "--"]
    else:
        suffix = ".exe" if target == "x86_64-windows" or os.name == "nt" else ""
        binary = str(work / f"lock{suffix}")
        verification = [] if stage0 or target == "native" else ["--verify-output"]
        subprocess.run([compiler, "build", "--release", *verification, "-t", target, "-o",
                        binary, str(SOURCE)], cwd=work, env=settings, check=True, timeout=90)
        command = [*prefix, binary]
    exercise_locks(command, target, work, settings)
    print(f"PASS {'Stage 0' if stage0 else 'Selfhost'} {target} byte-range locks", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path)
    parser.add_argument("--wine")
    parser.add_argument("--targets", default=",".join(TARGETS))
    args = parser.parse_args()
    targets = args.targets.split(",")
    if not targets or set(targets) - set(TARGETS):
        parser.error("--targets must name the supported targets")
    settings = {**os.environ, "QQ_STD": str(ROOT / "std")}
    compilers = [(str(args.qq.resolve()), False)]
    if args.qqc:
        compilers.append((str(args.qqc.resolve()), True))
    with tempfile.TemporaryDirectory(prefix="qq_fs_range_") as temp:
        for compiler, stage0 in compilers:
            for target in targets:
                if stage0 and target not in ("native", "interp"):
                    continue
                prefix = () if target == "interp" else runner(target, args.wine)
                if prefix is None:
                    print(f"SKIP {target} needs a host runner", flush=True)
                    continue
                work = Path(temp) / f"{'stage0' if stage0 else 'selfhost'}-{target}"
                work.mkdir()
                with locks.runner_environment(target, prefix, work, settings) as child:
                    exercise(compiler, target, prefix, work, child, stage0)


if __name__ == "__main__":
    main()
