#!/usr/bin/env python3
"""Exercise direct Linux signal installation, wakeups and interrupted waits."""
import argparse
from contextlib import ExitStack, contextmanager
import platform
import re
import select
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from direct_host import OutputMismatch, require_output
from direct_linux import programs, started

ACCEPT_TERMINAL = "signal_accept_terminal_linux"
CONNECT_TIMEOUT = "signal_connect_timeout_linux"
READY_CASES = ("signal_linux", "signal_waiters_linux", "signal_accept_linux", "signal_net_read_deadline_linux", "net_udp_signal_linux")
CASES = (*READY_CASES, ACCEPT_TERMINAL, CONNECT_TIMEOUT, "signal_sleep_linux")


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
        proc = subprocess.run(command, stdin=listener, timeout=5, capture_output=True)
        require_output(ACCEPT_TERMINAL, proc.returncode, proc.stdout, proc.stderr)
        if fcntl.fcntl(listener, fcntl.F_GETFL) != flags:
            raise RuntimeError("accept did not restore the listener flags")


def connect_elapsed(mode, status, out, err, wall_ms):
    if status or err or not re.fullmatch(rb"(?:0|[1-9][0-9]{0,19})\n", out):
        raise OutputMismatch(mode, status, out, err)
    ms = int(out)
    if not 250 <= ms <= wall_ms:
        raise RuntimeError(f"{mode}: connect reported {ms} ms, budget 250 ms, process ran {wall_ms} ms")
    return ms


@contextmanager
def pending_connect(command, mode):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        # Fill the only queued connection so the next handshake has to wait.
        listener.listen(0)
        listener.settimeout(5)
        address = listener.getsockname()
        with socket.create_connection(address, timeout=5):
            start = time.monotonic_ns()
            with started([*command, str(address[1]), mode], stderr=subprocess.PIPE) as proc:
                yield listener, proc, start


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("interrupted connect did not finish")
    return left


def _reply_to_fixture(listener, proc, deadline):
    # A different local client can arrive before the interrupted handshake resumes.
    # Drain the full queue while the child reports its port, in either order.
    listener.setblocking(False)
    port = b""
    address = None
    peers = {}
    with ExitStack() as stack:
        while address not in peers:
            ready, _, _ = select.select([proc.stdout, listener], [], [], _remaining(deadline))
            if proc.stdout in ready:
                part = proc.stdout.read1(7)
                port += part
                if not part or proc.poll() is not None:
                    out, err = proc.communicate(timeout=_remaining(deadline))
                    raise OutputMismatch("connect before reply", proc.returncode, port + out, err)
                if not re.fullmatch(rb"[1-9][0-9]{0,4}\n?", port) or int(port) > 65535:
                    raise RuntimeError(f"invalid connected port {port!r}")
                if port.endswith(b"\n"):
                    address = ("127.0.0.1", int(port))
            if listener in ready:
                try:
                    peer, remote = listener.accept()
                except BlockingIOError:
                    continue
                peers[remote] = stack.enter_context(peer)
        peer = peers[address]
        peer.settimeout(_remaining(deadline))
        peer.sendall(b"G")


def check_connect_timeout(command):
    elapsed = {}
    for mode in ("control", "taken", "during"):
        with pending_connect(command, mode) as (_, proc, start):
            if mode == "during":
                _wait_for_syscall(proc, "poll")
            if mode != "control":
                proc.send_signal(signal.SIGTERM)
            out, err = proc.communicate(timeout=5)
            wall_ms = (time.monotonic_ns() - start) // 1_000_000
        elapsed[mode] = connect_elapsed(mode, proc.returncode, out, err, wall_ms)
    for mode in ("accept", "refuse"):
        with pending_connect(command, mode) as (listener, proc, _):
            _wait_for_syscall(proc, "connect")
            proc.send_signal(signal.SIGTERM)
            _wait_for_syscall(proc, "poll")
            proc.send_signal(signal.SIGHUP)
            deadline = time.monotonic() + 5
            if mode == "refuse":
                listener.close()
            else:
                _reply_to_fixture(listener, proc, deadline)
            out, err = proc.communicate(timeout=_remaining(deadline))
            require_output(mode, proc.returncode, out, err)
    return ", ".join(f"{mode} {ms} ms" for mode, ms in elapsed.items())


def _wait_for_syscall(proc, operation):
    # READY precedes the syscall. Confirm the host call is in flight before signaling.
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        numbers = {"sleep": {"35", "230"}, "connect": {"42"}, "poll": {"7", "271"}}
    elif machine in ("aarch64", "arm64", "riscv64"):
        numbers = {"sleep": {"101", "115"}, "connect": {"203"}, "poll": {"73"}}
    else:
        raise RuntimeError(f"unknown Linux syscall numbers for {machine}")
    syscall = Path(f"/proc/{proc.pid}/syscall")
    deadline = time.monotonic() + 2
    while proc.poll() is None and time.monotonic() < deadline:
        try:
            current = syscall.read_text().partition(" ")[0]
        except FileNotFoundError:
            break
        if current in numbers[operation]:
            return
        time.sleep(0.002)
    raise RuntimeError(f"child never entered {operation} (exit {proc.poll()})")


def check_sleep(command):
    start = time.monotonic()
    with started(command, stderr=subprocess.PIPE) as proc:
        if sys.platform == "darwin":
            time.sleep(0.05)
        else:
            _wait_for_syscall(proc, "sleep")
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=5)
        elapsed = time.monotonic() - start
        if out or err or (proc.returncode == 0 and elapsed < 0.25):
            raise OutputMismatch(f"sleep took {elapsed:.3f}s", proc.returncode, out, err)
        return proc.returncode


def interrupt(command, *, marker=b"READY\n", ready_fd=True, expect_zero=False):
    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        with started(command, marker=marker, stdin=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            if ready_fd:
                proc.stdin.write(b"x")
                proc.stdin.flush()
            proc.send_signal(signum)
            proc.wait(timeout=5)
            out, err = proc.communicate(timeout=1)
            expected = 0 if expect_zero else signum
            require_output(signum.name, proc.returncode, out, err, expected_status=expected)


def check(commands) -> int:
    for command in commands:
        executable = command[-1]
        name = Path(executable).stem
        if name == CONNECT_TIMEOUT:
            try:
                elapsed = check_connect_timeout(command)
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                print(f"{executable}: connect timeout failed: {error}", file=sys.stderr)
                return 1
            print(f"{executable}: blocking connect resumed and timed connect kept its deadline ({elapsed})")
            continue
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
        try:
            interrupt(command, expect_zero=is_accept)
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            print(f"{executable}: signal failed: {error}", file=sys.stderr)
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
        return check(programs(args.qq.resolve(), Path(directory), CASES))


if __name__ == "__main__":
    raise SystemExit(main())
