#!/usr/bin/env python3
"""Preserve listener alias updates during signal-aware Darwin accept."""

import argparse
import fcntl
from itertools import product
import os
from pathlib import Path
import platform
import select
import socket
import subprocess
import sys
import tempfile

from direct_host import verified_artifact

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "bench/fixtures/darwin_signal_listener_flags"


def flags(sock: socket.socket) -> int:
    return fcntl.fcntl(sock, fcntl.F_GETFL)


def check_case(binary: Path, dylib: Path, nonblock: bool, append: bool, error: bool) -> None:
    with socket.socket() as listener, listener.dup() as alias, socket.socket() as client:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        client.settimeout(5)
        client.connect(listener.getsockname())
        if not select.select([listener], [], [], 5)[0]:
            raise RuntimeError("listener did not become readable")
        initial = flags(alias) & ~(os.O_NONBLOCK | os.O_APPEND)
        initial |= (os.O_NONBLOCK if nonblock else 0) | (os.O_APPEND if append else 0)
        fcntl.fcntl(alias, fcntl.F_SETFL, initial)
        if flags(alias) != initial:
            raise RuntimeError(f"listener did not take initial flags {initial:#x}")

        child_env = {"DYLD_INSERT_LIBRARIES": str(dylib)}
        if error:
            child_env["QQ_TEST_ACCEPT_ERROR"] = "1"
        result = subprocess.run(
            [binary], stdin=listener, capture_output=True, env=child_env, check=False, timeout=5,
        )
        expected = b"FAILED\n" if error else b"ACCEPTED\n"
        if result.returncode or result.stdout != expected or result.stderr != b"INTERPOSE UPDATED\n":
            raise RuntimeError(f"accept exit {result.returncode}, {result.stdout!r}, {result.stderr!r}")
        actual = flags(alias)
        wanted = initial ^ os.O_APPEND
        if actual != wanted:
            raise RuntimeError(f"listener flags {actual:#x}, expected {wanted:#x}")


def check_image(binary: Path, dylib: Path) -> int:
    failures = 0
    for nonblock, append, error in product((False, True), repeat=3):
        case = f"{binary.name} nonblock={nonblock} append={append} error={error}"
        try:
            check_case(binary, dylib, nonblock, append, error)
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            print(f"FAIL {case}: {exc}", flush=True)
            failures += 1
        else:
            print(f"PASS {case}", flush=True)
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "darwin" or platform.machine() != "arm64":
        parser.error("native Apple Silicon is required")

    failures = 0
    with tempfile.TemporaryDirectory(prefix="qq-darwin-listener-flags-") as raw:
        temp = Path(raw).resolve()
        dylib = temp / "listener_alias.dylib"
        subprocess.run(
            ["xcrun", "clang", "-arch", "arm64", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2",
             "-dynamiclib", FIXTURE.with_suffix(".c"), "-o", dylib],
            check=True, timeout=30,
        )
        for release in (False, True):
            binary = temp / ("release" if release else "development")
            receipt = binary.with_suffix(".json")
            options = ["--release"] if release else []
            subprocess.run(
                [args.qq.resolve(), "build", *options, "--verify-output", "--receipt", receipt,
                 "-t", "aarch64", "-o", binary, FIXTURE.with_suffix(".qq")],
                cwd=ROOT, check=True, timeout=30,
            )
            verified_artifact(receipt.read_bytes(), binary, "aarch64", release)
            failures += check_image(binary, dylib)
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
