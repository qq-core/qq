#!/usr/bin/env python3
"""Observe the poll budgets for idle UDP receives with and without cancellation."""

import argparse
from contextlib import contextmanager, suppress
import os
import platform
from pathlib import Path
import re
import selectors
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

from direct_host import OutputMismatch

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tests" / "qq" / "net_udp_cancel_linux.qq"
MODES = ("cancel", "deadline")
READY = re.compile(rb"wait (\d{1,5}) (\d{1,5})\n")


def observe_poll(child):
    data = {"out": bytearray(), "trace": bytearray()}
    with selectors.DefaultSelector() as s:
        s.register(child.stdout, selectors.EVENT_READ, "out")
        s.register(child.stderr, selectors.EVENT_READ, "trace")
        end = time.monotonic() + 10
        while s.get_map() and (left := end - time.monotonic()) > 0:
            for event, _ in s.select(left):
                chunk = os.read(event.fd, 4096)
                if chunk:
                    data[event.data].extend(chunk)
                else:
                    s.unregister(event.fileobj)
            marker = READY.fullmatch(data["out"])
            if marker:
                port, control = marker.groups()
                # Match the endpoint because the interpreters have their own descriptor tables.
                args = rb"\(\[\{fd=\d+<UDP:\[127\.0\.0\.1:" + port + rb"\]>, events=POLLIN\}[^\]]*\], \d+, "
                if re.search(rb"\bp?poll" + args, data["trace"]):
                    return int(port), int(control), args, bytes(data["trace"])
    raise AssertionError(f"No poll observed for the UDP endpoint\n{data['out']!r}\n{data['trace'][-4000:]!r}")


def requested_ns(args, trace):
    if hit := re.search(rb"\bpoll" + args + rb"(-?\d+)(?:\)| <unfinished)", trace):
        return int(hit[1]) * 1_000_000
    if hit := re.search(rb"\bppoll" + args + rb"\{tv_sec=(\d+), tv_nsec=(\d+)\}", trace):
        return int(hit[1]) * 1_000_000_000 + int(hit[2])
    raise AssertionError(f"UDP poll did not report a finite budget\n{trace[-4000:]!r}")


@contextmanager
def running(command, cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE):
    with subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                          start_new_session=os.name == "posix") as child:
        try:
            yield child
        except BaseException:
            if os.name == "posix":
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
            else:
                child.kill()
            raise


def reply(mode, port, control):
    if not 0 < port <= 65535 or not 0 <= control <= 65535:
        raise AssertionError(f"Invalid UDP ports {port}, {control}")
    if mode == "cancel":
        if not control or control == port:
            raise AssertionError(f"Unexpected UDP cancellation port {control}")
        target, payload = control, b"c"
    else:
        if control:
            raise AssertionError(f"Unexpected UDP cancellation port {control}")
        target, payload = port, b"ok"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer:
        peer.sendto(payload, ("127.0.0.1", target))


def wait_marker(child, out):
    # Files support partial reads on hosts where selectors cannot watch pipes.
    end = time.monotonic() + 10
    with out.open("rb") as reader:
        line = b""
        while len(line) < 64 and b"\n" not in line:
            chunk = reader.read(64 - len(line))
            if chunk:
                line += chunk
            elif child.poll() is not None:
                break
            elif time.monotonic() >= end:
                raise TimeoutError(f"No UDP ready marker, got {line!r}")
            else:
                time.sleep(0.01)
    return READY.fullmatch(line)


def exercise_program(command, folder):
    out, err = folder / "udp.out", folder / "udp.err"
    for mode in MODES:
        with out.open("wb") as stdout, err.open("wb") as stderr, \
                running([*command, mode], folder, stdout, stderr) as child:
            marker = wait_marker(child, out)
            sent = marker and child.poll() is None
            if sent:
                reply(mode, int(marker[1]), int(marker[2]))
                child.wait(timeout=5)
            with out.open("rb") as result, err.open("rb") as log:
                line = result.read(64)
                log.seek(max(0, err.stat().st_size - 4000))
                detail = log.read(4000)
            if not sent or child.returncode or line != marker[0] or detail:
                raise OutputMismatch(f"UDP {mode}", child.returncode, line, detail)


def exercise(command, modes=MODES, *, check_budget=True):
    for mode in modes:
        trace_command = ["strace", "-f", "-qq", "-yy", "-e", "trace=poll,ppoll", *command, mode]
        with running(trace_command, ROOT) as child:
            port, control, pattern, initial = observe_poll(child)
            reply(mode, port, control)
            out, trace = child.communicate(timeout=5)
            if child.returncode or out:
                raise AssertionError(f"UDP {mode} exited {child.returncode}\n{out!r}\n{trace[-4000:]!r}")
            if mode == "deadline" or check_budget:
                wait_ns = requested_ns(pattern, initial + trace)
                lo, hi = (0, 10_000_000) if mode == "cancel" else (10_000_000, 30_000_000_000)
                if not lo < wait_ns <= hi:
                    raise AssertionError(f"UDP {mode} requested {wait_ns} ns, expected ({lo}, {hi}]")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--qqc", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "linux" or not shutil.which("strace"):
        print("SKIP UDP cancellation requires Linux and strace")
        return
    os.environ.update(QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-udp-cancel-") as tmp:
        binary = Path(tmp) / "wait"
        c_source = binary.with_suffix(".c")
        for label, compiler in (("Stage 0 C11", args.qqc), ("Selfhost C11", args.qq)):
            subprocess.run(
                [compiler.resolve(), "build", "--release", "-t", "c11", "-o", c_source, SOURCE],
                check=True, timeout=60, cwd=ROOT,
            )
            subprocess.run(
                ["clang", "-std=c11", "-O2", "-fno-strict-aliasing", "-pthread", c_source, "-lm", "-o", binary],
                check=True, timeout=60, cwd=ROOT,
            )
            exercise([binary])
            print(f"PASS {label} handles UDP cancellation and deadline-only waits")
        host = platform.machine()
        if host in ("x86_64", "aarch64", "riscv64"):
            subprocess.run(
                [args.qq.resolve(), "build", "--release", "-t", host + "-linux", "--verify-output",
                 "-o", binary, SOURCE],
                check=True, timeout=60, cwd=ROOT,
            )
            exercise([binary])
            print("PASS Selfhost direct handles UDP cancellation and deadline-only waits")
        # The Selfhost interpreter may split poll calls while another guest thread runs.
        exercise([args.qq.resolve(), "run", "--release", "--strict-borrows", "-t", "interp", SOURCE, "--"],
                 check_budget=False)
        print("PASS Selfhost interpreter handles UDP cancellation and deadline-only waits")
        # Stage 0's interpreter has no thread spawn support.
        exercise([args.qqc.resolve(), "run", "--release", "-t", "interp", SOURCE, "--"], ("deadline",))
        print("PASS Stage 0 interpreter handles deadline-only UDP waits")


if __name__ == "__main__":
    main()
