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
import time

from direct_host import direct_runner

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tests/qq/fs_range_lock.qq"
TARGETS = ("native", "x86_64-linux", "aarch64-linux", "riscv64-linux", "aarch64",
           "x86_64-windows", "interp", "wasm32-wasi")
TIMEOUT = 20


def run(prefix, mode, work, settings):
    proc = subprocess.run([*prefix, mode], cwd=work, env=settings, capture_output=True,
                          timeout=TIMEOUT)
    if proc.returncode:
        raise AssertionError(f"{mode} exited {proc.returncode}: {proc.stdout!r} {proc.stderr!r}")


def marker(proc, work, path):
    deadline = time.monotonic() + TIMEOUT
    while not (work / path).exists():
        if proc.poll() is not None:
            raise AssertionError(f"holder exited {proc.returncode} before {path}")
        if time.monotonic() >= deadline:
            raise AssertionError(f"holder did not acknowledge {path}")
        time.sleep(0.01)


def contention(prefix, work, settings, mode):
    work.mkdir()
    (work / "data").write_bytes(b"x")
    with subprocess.Popen([*prefix, f"hold-{mode}"], cwd=work, env=settings,
                          stdin=subprocess.PIPE, stderr=subprocess.PIPE) as holder:
        try:
            marker(holder, work, "held")
            probe = "against-shared" if mode == "shared" else "against-exclusive"
            run(prefix, probe, work, settings)
            holder.stdin.write(b"r")
            holder.stdin.flush()
            if mode != "exclusive":
                marker(holder, work, "released")
                run(prefix, "reacquire", work, settings)
                holder.stdin.write(b"r")
                holder.stdin.flush()
            _, stderr = holder.communicate(timeout=TIMEOUT)
            if holder.returncode:
                raise AssertionError(f"holder exited {holder.returncode}: {stderr!r}")
        finally:
            if holder.poll() is None:
                holder.kill()
                holder.wait(timeout=5)
    run(prefix, "reacquire", work, settings)
    if (work / "data").read_bytes() != b"x":
        raise AssertionError("locking changed the file")


def runner(target, wine):
    if target == "native":
        return ()
    if target == "x86_64-windows":
        if platform.system() == "Windows":
            return ()
        return (wine,) if wine else None
    if target == "wasm32-wasi":
        wasmtime = shutil.which("wasmtime")
        return (wasmtime, "run", "--dir=.") if wasmtime else None
    return direct_runner(target, ROOT)


def exercise(compiler, target, prefix, work, settings, stage0):
    work.mkdir()
    (work / "data").write_bytes(b"x")
    if target == "interp":
        flags = [] if stage0 else ["--strict-borrows"]
        command = [compiler, "run", "-t", target, *flags, str(SOURCE), "--"]
        run(command, "fallback", work, settings)
    else:
        suffix = ".exe" if target == "x86_64-windows" or os.name == "nt" else ""
        binary = str(work / f"lock{suffix}")
        verification = [] if stage0 or target == "native" else ["--verify-output"]
        subprocess.run([compiler, "build", "--release", *verification, "-t", target, "-o",
                        binary, str(SOURCE)], cwd=work, env=settings, check=True, timeout=90)
        command = [*prefix, binary]
        if target == "wasm32-wasi":
            run(command, "fallback", work, settings)
        else:
            run(command, "validate", work, settings)
            modes = ["shared", "exclusive"]
            posix = target.endswith("-linux") or target == "aarch64" or (
                target == "native" and platform.system() in ("Linux", "Darwin"))
            if posix:
                modes.append("posix-close")
            for mode in modes:
                contention(command, work / mode, settings, mode)
    print(f"PASS {'Stage 0' if stage0 else 'Selfhost'} {target} byte-range locks", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path)
    parser.add_argument("--wine", default=shutil.which("wine64") or shutil.which("wine"))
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
                exercise(compiler, target, prefix, work, settings, stage0)


if __name__ == "__main__":
    main()
