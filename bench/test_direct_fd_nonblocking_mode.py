#!/usr/bin/env python3
"""Check that Linux direct runtimes preserve unrelated descriptor status flags."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from direct_host import direct_runner, verified_artifact
from direct_linux import ROOT, TARGETS

PROBE = """import std/os

main() int uses io net:
 trust {fd_set_nonblock(1, os.argc() > 1)}
"""

GETFL = "fcntl(1, F_GETFL)"


def trace_mode(tool, command, log, enabled, *, stale_at=None):
    import fcntl

    trace = [tool, "-qq", "-o", log, "-e", "trace=fcntl,ioctl"]
    if stale_at is not None:
        trace += ["-e", f"inject=fcntl:retval=0:when={stale_at}"]
    with tempfile.TemporaryFile() as output:
        fd = output.fileno()
        original = fcntl.fcntl(fd, fcntl.F_GETFL)
        status = (original | os.O_APPEND) & ~os.O_NONBLOCK
        if not enabled:
            status |= os.O_NONBLOCK
        fcntl.fcntl(fd, fcntl.F_SETFL, status)
        subprocess.run([*trace, *command, *(["enable"] if enabled else [])],
                       stdin=subprocess.DEVNULL, stdout=output, check=True, timeout=10)
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    rows = [line for line in log.read_text().splitlines() if line.startswith("fcntl(")]
    return flags, rows


def check_target(compiler, tool, source, target, release):
    runner = direct_runner(target, ROOT)
    if runner is None:
        raise RuntimeError(f"no runner available for {target}")
    work = source.parent
    mode = "release" if release else "dev"
    binary = work / f"{target}-{mode}"
    receipt, log = binary.with_suffix(".json"), binary.with_suffix(".trace")
    options = ["--release"] if release else []
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    subprocess.run([compiler, "build", "-t", target, *options, "--verify-output",
                    "--receipt", receipt, "-o", binary, source],
                   cwd=work, env=settings, check=True, timeout=30)
    verified_artifact(receipt.read_bytes(), binary, target, release)
    command = (*runner, binary)
    discarded = []
    for enabled in (False, True):
        flags, rows = trace_mode(tool, command, log, enabled)
        # If the runtime reads a snapshot, return one from before O_APPEND was set.
        stale_at = next((i for i, row in enumerate(rows, 1) if row.startswith(GETFL)), None)
        if stale_at is not None:
            flags, rows = trace_mode(tool, command, log, enabled, stale_at=stale_at)
            injected = [row for row in rows if "(INJECTED)" in row]
            if len(injected) != 1 or not injected[0].startswith(GETFL):
                raise RuntimeError(f"{target} did not inject the intended flag snapshot")
        if bool(flags & os.O_NONBLOCK) != enabled:
            raise RuntimeError(f"{target} did not set nonblocking mode to {int(enabled)}")
        if not flags & os.O_APPEND:
            discarded.append(int(enabled))
    if discarded:
        raise RuntimeError(f"{target} {mode} discarded O_APPEND for modes {discarded}")
    print(f"PASS {target} {mode} nonblocking transitions preserve O_APPEND")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", required=True, type=Path)
    parser.add_argument("--target", choices=TARGETS, action="append")
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        print("SKIP direct Linux file status flag test")
        return
    tool = shutil.which("strace")
    if tool is None:
        parser.error("strace is required for the Linux flag snapshot check")
    with tempfile.TemporaryDirectory(prefix="qq-direct-fd-mode-") as temp:
        source = Path(temp).resolve() / "probe.qq"
        source.write_text(PROBE, encoding="ascii")
        for target in args.target or TARGETS:
            for release in (False, True):
                check_target(args.qq.resolve(), tool, source, target, release)


if __name__ == "__main__":
    main()
