#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verify the RV64 capture deadline, two streams, and child cleanup."""
from __future__ import annotations

import argparse
import ctypes
import os
import platform
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from test_process_capture import snapshot

ROOT = Path(__file__).resolve().parents[1]
PROBE = r'''import std/bytes
import std/fs
import std/io
import std/os
import std/str

_capture(ms,max_bytes uint,argv const []str) uses io alloc:
 res=os.capture_timeout(argv,ms,max_bytes) catch:
  timeout: { io.println("timeout"); return }
  limit: { io.println("limit"); return }
  exec: { io.println("exec"); return }
  io: { io.println("io"); return }
  unsupported: { io.println("unsupported"); return }
 out_crc=bytes.crc32_bytes(res.stdout[..])
 err_crc=bytes.crc32_bytes(res.stderr[..])
 io.println(f"ok {res.code} {res.stdout.len} {out_crc} {res.stderr.len} {err_crc}")

main() int uses io alloc:
 ms=str.parse_u64(arg(1)) !_: return 90
 max_bytes=str.parse_u64(arg(2)) !_: return 91
 count=str.parse_u64(arg(3)) !_: return 92
 argv=[arg(4),arg(5),arg(6)]
 fd_dir=f"/proc/{os.pid()}/fd"
 before=fs.list_dir(fd_dir.as_str()) !_: return 93
 for _..count: _capture(ms,max_bytes,argv)
 after=fs.list_dir(fd_dir.as_str()) !_: return 94
 if before.len()!=after.len(): return 95
 0
'''


def require(condition: bool, detail: object) -> None:
    if not condition:
        raise RuntimeError(detail)


def reap_adopted(pids: list[int]) -> dict[int, int]:
    pending = set(pids)
    adopted = {}
    deadline = time.monotonic() + 1
    while pending:
        for pid in sorted(pending):
            try:
                reaped, status = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                pending.remove(pid)
                continue
            if reaped:
                adopted[pid] = status
                pending.remove(pid)
        if pending and time.monotonic() >= deadline:
            # The runner has exited. These are still children of this test.
            for pid in pending:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                os.waitpid(pid, 0)
            raise RuntimeError(("capture left running children", sorted(pending)))
        if pending:
            time.sleep(0.005)
    return adopted


def run_case(prefix: list[str], exe: Path, child: Path, work: Path, label: str, mode: str,
             ms: int, cap: int, count: int, expected: str, starts: int,
             close_stdin: bool = False) -> None:
    marks = work / f"{label}.pids"
    command = [*prefix, str(exe), str(ms), str(cap), str(count), str(child), mode, str(marks)]
    start = time.monotonic()
    proc = subprocess.Popen(command, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            preexec_fn=(lambda: os.close(0)) if close_stdin else None)
    timed_out = False
    try:
        try:
            stdout, stderr = proc.communicate(timeout=4 + ms * count / 1000 if ms < 3000 else 4)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            stdout, stderr = proc.communicate(timeout=2)
    finally:
        rows = [line.split() for line in marks.read_text().splitlines()] if marks.exists() else []
        adoptees = reap_adopted([int(pid) for _, pid in rows])
    elapsed = time.monotonic() - start
    require(not timed_out and proc.returncode == 0 and not stderr and stdout == expected.encode(),
            (label, proc.returncode, timed_out, stdout, stderr))
    require(sum(kind == "leader" for kind, _ in rows) == starts, (label, rows))
    descendants = {int(pid) for kind, pid in rows if kind == "descendant"}
    require(len(descendants) == (1 if mode == "descendant" else 0), (label, rows))
    require(set(adoptees) == descendants and
            all(os.waitstatus_to_exitcode(status) == -signal.SIGKILL for status in adoptees.values()),
            (label, rows, adoptees))
    # A missing deadline waits for the fixture's five-second hold.
    if mode in ("closed", "descendant", "flood") and count == 1:
        require(ms / 1000 * 0.9 <= elapsed < 4, (label, elapsed))
    print(f"{label} ok", flush=True)


def exercise(qq: Path, cc: str, prefix: list[str], work: Path) -> None:
    source = work / "probe.qq"
    source.write_text(PROBE)
    child = work / "child"
    subprocess.run([cc, "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror",
                    str(ROOT / "bench/fixtures/capture_rv64_timeout.c"), "-o", str(child)],
                   cwd=work, check=True, timeout=30)
    out = bytes(range(256)) * 256
    err = bytes(reversed(range(256))) * 256
    small = snapshot(b"o\x00ut\xff", b"err", 127)
    for profile, flags in (("dev", []), ("release", ["--release"])):
        exe = work / profile
        receipt = work / f"{profile}.json"
        subprocess.run([str(qq), "build", *flags, "-t", "riscv64-linux", "--verify-output",
                        "--receipt", str(receipt), "-o", str(exe), str(source)],
                       cwd=work, check=True, timeout=60)
        cases = [
            ("small", "small", 2000, 5, 1, small, 1),
            ("signal", "signal", 2000, 1, 1, snapshot(b"", b"", -15), 1),
            ("dual", "dual", 2000, len(out), 1, snapshot(out, err, 23), 1),
            ("closed", "closed", 300, 2048, 1, "timeout\n", 1),
            ("descendant", "descendant", 500, 2048, 1, "timeout\n", 1),
            ("flood", "flood", 100, 1 << 29, 1, "timeout\n", 1),
            ("reuse", "closed", 150, 2048, 8, "timeout\n" * 8, 8),
            ("limit", "limit", 2000, 2048, 1, "limit\n", 1),
            ("missing", "small", 2000, 5, 1, "exec\n", 0),
            ("zero", "small", 0, 5, 1, "timeout\n", 0),
            ("huge", "small", (1 << 64) - 1, 5, 1, small, 1),
            ("stdin_closed", "small", 2000, 5, 1, small, 1),
        ]
        for label, mode, ms, cap, count, expected, starts in cases:
            target = work / "missing" if label == "missing" else child
            run_case(prefix, exe, target, work, f"{profile}-{label}", mode,
                     ms, cap, count, expected, starts, close_stdin=label == "stdin_closed")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", default=str(ROOT / "bin/qq"))
    parser.add_argument("--runner", default=shutil.which("qemu-riscv64") or shutil.which("qemu-riscv64-static"))
    parser.add_argument("--cc", default=shutil.which("cc"))
    parser.add_argument("--allow-missing", action="store_true")
    args = parser.parse_args()
    native = platform.machine() == "riscv64"
    if platform.system() != "Linux" or not args.cc or not (native or args.runner):
        if args.allow_missing:
            print("skip RV64 timed capture without Linux, a host C compiler and RV64 execution")
            return
        raise RuntimeError("RV64 timed capture requires Linux, cc, and native RV64 or qemu-riscv64")
    # Orphaned fixture descendants are reparented here so their status can be checked.
    libc = ctypes.CDLL(None, use_errno=True)
    require(libc.prctl(36, 1, 0, 0, 0) == 0, ("set child subreaper", ctypes.get_errno()))
    prefix = [] if native else [args.runner]
    with tempfile.TemporaryDirectory(prefix="qq-rv64-capture-") as directory:
        exercise(Path(args.qq).resolve(), args.cc, prefix, Path(directory))


if __name__ == "__main__":
    main()
