#!/usr/bin/env python3
"""Exercise direct Linux signal installation, poll wakeups and interrupted sleep."""
import argparse
import platform
import select
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from direct_linux import programs, started

ACCEPT_TERMINAL = "signal_accept_terminal_linux"
CASES = ("signal_linux", "signal_waiters_linux", "signal_accept_linux", ACCEPT_TERMINAL, "signal_sleep_linux")


def check_accept_terminal(command):
    import fcntl

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.shutdown(socket.SHUT_RDWR)
        poller = select.poll()
        poller.register(listener, select.POLLIN)
        events = poller.poll(0)
        if events != [(listener.fileno(), select.POLLHUP)]:
            raise RuntimeError(f"shut-down listener returned unexpected poll events {events}")
        flags = fcntl.fcntl(listener, fcntl.F_GETFL)
        subprocess.run(command, stdin=listener, timeout=5, check=True)
        if fcntl.fcntl(listener, fcntl.F_GETFL) != flags:
            raise RuntimeError("accept did not restore the listener flags")


def _wait_for_sleep(proc):
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        sleep_syscalls = {"35", "230"}
    elif machine in ("aarch64", "arm64", "riscv64"):
        sleep_syscalls = {"101", "115"}
    else:
        raise RuntimeError(f"unknown Linux sleep syscall numbers for {machine}")
    # READY precedes nanosleep. Confirm the syscall is in flight before signaling.
    syscall = Path(f"/proc/{proc.pid}/syscall")
    deadline = time.monotonic() + 2
    while proc.poll() is None and time.monotonic() < deadline:
        if syscall.read_text().partition(" ")[0] in sleep_syscalls:
            return
        time.sleep(0.002)
    raise RuntimeError("child never entered a sleep syscall")


def check_sleep(command):
    start = time.monotonic()
    with started(command, stderr=subprocess.PIPE) as proc:
        if sys.platform == "darwin":
            time.sleep(0.05)
        else:
            _wait_for_sleep(proc)
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=5)
        elapsed = time.monotonic() - start
        if out or err or (proc.returncode == 0 and elapsed < 0.25):
            raise RuntimeError(f"sleep took {elapsed:.3f}s, exit {proc.returncode}, stdout {out[:80]!r}, "
                               f"stderr {err[:80]!r}")
        return proc.returncode


def check(commands) -> int:
    for command in commands:
        executable = command[-1]
        name = Path(executable).stem
        if name == ACCEPT_TERMINAL:
            try:
                check_accept_terminal(command)
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                print(f"{executable}: accept after shutdown failed: {error}", file=sys.stderr)
                return 1
            print(f"{executable}: accept returned on POLLHUP and restored listener flags")
            continue
        if name.startswith("signal_sleep"):
            try:
                status = check_sleep(command)
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                print(f"{executable}: interrupted sleep failed: {error}", file=sys.stderr)
                return 1
            if status != 0:
                print(f"{executable}: interrupted sleep returned {status}", file=sys.stderr)
                return 1
            print(f"{executable}: sleep preserved its duration across signals")
            continue
        is_accept = name.startswith("signal_accept")
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            try:
                with started(command, stdin=subprocess.PIPE) as proc:
                    proc.stdin.write(b"x")
                    proc.stdin.flush()
                    proc.send_signal(sig)
                    status = proc.wait(timeout=5)
            except (RuntimeError, subprocess.TimeoutExpired) as error:
                print(f"{executable}: signal {sig} failed: {error}", file=sys.stderr)
                return 1
            expected = 0 if is_accept else sig
            if status != expected:
                print(f"{executable}: signal {sig} returned {status}, expected {expected}", file=sys.stderr)
                return 1
        case = "concurrent accept" if is_accept else "poll"
        print(f"{executable}: ready-fd {case} wake passed for INT, TERM, HUP")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, help="build and run all direct Linux fixtures")
    parser.add_argument("commands", nargs="*", help="prebuilt executables with optional runner prefixes")
    args = parser.parse_args()
    if bool(args.qq) == bool(args.commands):
        parser.error("provide --qq or prebuilt executables")
    if args.commands:
        return check(map(shlex.split, args.commands))
    with tempfile.TemporaryDirectory(prefix="qq-signal-linux-") as directory:
        cases = (*CASES, "signal_net_read_deadline_linux")
        return check(programs(args.qq.resolve(), Path(directory), cases))


if __name__ == "__main__":
    raise SystemExit(main())
