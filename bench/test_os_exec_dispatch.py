#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check redirect hook reachability and verify the Win64 launchers."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

SOURCE = '''import std/os

main() int uses io alloc: os.{method}(["qq"])
'''

WIN_SOURCE = '''import std/os

main() int uses io alloc:
 args=[os.argv(1),"roundtrip"]
 {body}
'''

WIN_LAUNCHERS = (
    ("exec", "os.exec(args[..])"),
    ("exec_stderr", "os.exec_stderr(args[..])"),
    ("capture", "_=os.capture(args[..]) !_ {return 1}\n 0"),
    ("capture_timeout", "_=os.capture_timeout(args[..],500) !_ {return 1}\n 0"),
)


def verify_windows_launchers(compiler, work, settings):
    for method, body in WIN_LAUNCHERS:
        source = work / f"win-{method}.qq"
        source.write_text(WIN_SOURCE.format(body=body), encoding="ascii")
        for profile, flags in (("debug", ()), ("release", ("--release",))):
            artifact = work / f"win-{method}-{profile}.exe"
            subprocess.run([compiler, "build", *flags, "--verify-output", "-t", "x86_64-windows",
                            "-o", artifact, source], cwd=work, env=settings, check=True, timeout=60)
            print(f"PASS Win64 {profile} os.{method}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--std", type=Path)
    args = parser.parse_args()
    settings = dict(os.environ, QQ_NO_CACHE="1")
    if args.std is not None:
        settings["QQ_STD"] = str(args.std.resolve())
    compiler = args.qq.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        for method in ("exec", "exec_stderr"):
            src = work / f"{method}.qq"
            out = work / method
            src.write_text(SOURCE.format(method=method), encoding="ascii")
            subprocess.run([compiler, "build", "--release", "--profile", "--verify-output",
                            "-t", "x86_64-linux", "-o", out, src], cwd=work, env=settings, check=True, timeout=60)
            found = b"os._run_proc_stderr\x00" in out.read_bytes()
            if found != (method == "exec_stderr"):
                raise SystemExit(f"os.{method} redirect hook present: {found}")
            print(f"PASS os.{method} redirect hook present: {found}")
        verify_windows_launchers(compiler, work, settings)


if __name__ == "__main__":
    main()
