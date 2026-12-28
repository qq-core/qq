#!/usr/bin/env python3
"""Exercise status changes through a listener alias during signal-aware accept."""

import argparse
import fcntl
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import time

from direct_host import direct_runner, verified_artifact
from direct_linux import ROOT, TARGETS, started

SOURCE = ROOT / "bench/fixtures/signal_listener_alias.qq"


def flags(sock: socket.socket) -> int:
    return fcntl.fcntl(sock, fcntl.F_GETFL)


def check_alias(command: list[str | Path], cancel: bool, initial_append: bool) -> None:
    with socket.socket() as listener, listener.dup() as alias:
        # Avoid the loopback address used by other concurrent network fixtures.
        listener.bind(("127.0.0.2", 0))
        listener.listen()
        before = flags(alias)
        if initial_append:
            fcntl.fcntl(alias, fcntl.F_SETFL, before | os.O_APPEND)
            before = flags(alias)
        if before & os.O_NONBLOCK or bool(before & os.O_APPEND) != initial_append:
            raise RuntimeError(f"unexpected initial listener flags {before:#x}")

        with started(command, stdin=listener, stderr=subprocess.PIPE) as child:
            deadline = time.monotonic() + 5
            while not (during := flags(alias)) & os.O_NONBLOCK:
                if child.poll() is not None:
                    out, err = child.communicate()
                    raise RuntimeError(f"accept exited before the wait, {child.returncode}, {out!r}, {err!r}")
                if time.monotonic() >= deadline:
                    raise RuntimeError("accept did not enter the wait")
                time.sleep(0.001)
            changed = during ^ os.O_APPEND
            fcntl.fcntl(alias, fcntl.F_SETFL, changed)
            if flags(alias) != changed:
                raise RuntimeError("listener alias update did not complete")
            if cancel:
                child.send_signal(signal.SIGTERM)
            else:
                with socket.create_connection(listener.getsockname(), timeout=5):
                    pass
            stdout, stderr = child.communicate(timeout=5)
        expected = b"CANCELLED\n" if cancel else b"ACCEPTED\n"
        if child.returncode or stdout != expected or stderr:
            raise RuntimeError(f"unexpected accept result {child.returncode}, {stdout!r}, {stderr!r}")
        after = flags(alias)
        expected_flags = before ^ os.O_APPEND
        if after != expected_flags:
            raise RuntimeError(f"listener flags {after:#x}, expected {expected_flags:#x}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--target", choices=TARGETS, action="append")
    args = parser.parse_args()
    qq = args.qq.resolve()
    failures = 0
    with tempfile.TemporaryDirectory(prefix="qq-direct-listener-flags-") as raw:
        temp = Path(raw).resolve()
        for target in args.target or TARGETS:
            runner = direct_runner(target, ROOT)
            if runner is None:
                raise RuntimeError(f"no runner available for {target}")
            for release in (False, True):
                profile = "release" if release else "development"
                binary = temp / f"{target}-{profile}"
                receipt = binary.with_suffix(".json")
                options = ["--release"] if release else []
                subprocess.run([qq, "build", *options, "--verify-output", "--receipt", receipt,
                                "-t", target, "-o", binary, SOURCE], cwd=ROOT, check=True, timeout=30)
                verified_artifact(receipt.read_bytes(), binary, target, release)
                for cancel in (False, True):
                    for initial_append in (False, True):
                        outcome = "cancel" if cancel else "accept"
                        update = "clear" if initial_append else "set"
                        case = f"{target} {profile} {outcome} {update}"
                        try:
                            check_alias([*runner, binary], cancel, initial_append)
                        except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                            print(f"FAIL {case}: {error}", flush=True)
                            failures += 1
                        else:
                            print(f"PASS {case}", flush=True)
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
