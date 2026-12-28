#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check that the C11 process entry points compile and link for Windows."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
ENTRY_POINTS = {
    "exec": 'os.exec(["qq-process-platform-probe"])',
    "exec_stderr": 'os.exec_stderr(["qq-process-platform-probe"])',
    "capture": 'use out=os.capture(["qq-process-platform-probe"]) !_ {return 1}\n out.code',
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    exe = ".exe" if os.name == "nt" else ""
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release" / ("qqc" + exe))
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin" / ("qq" + exe))
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--cc", default="gcc" if os.name == "nt" else "x86_64-w64-mingw32-gcc")
    args = parser.parse_args()
    cc = shutil.which(args.cc)
    if cc is None:
        parser.error(f"MinGW compiler {args.cc!r} was not found")
    settings = dict(os.environ, QQ_NO_CACHE="1", QQ_STD=str(args.std.resolve()))
    with tempfile.TemporaryDirectory(prefix="qq_c11_process_") as tmp:
        work = Path(tmp).resolve()
        for name, body in ENTRY_POINTS.items():
            source = work / f"{name}.qq"
            source.write_text(f"import std/os\n\nmain() int uses alloc io:\n {body}\n", encoding="ascii")
            for stage, compiler in (("stage0", args.stage0), ("selfhost", args.selfhost)):
                for profile, flags in (("dev", ()), ("release", ("--release",))):
                    stem = f"{name}-{stage}-{profile}"
                    generated = work / f"{stem}.c"
                    subprocess.run([compiler.resolve(), "build", "-t", "c11", *flags, "-o", generated, source],
                                   cwd=work, env=settings, timeout=60, check=True)
                    subprocess.run([cc, "-std=c11", "-Werror=implicit-function-declaration",
                                    generated, "-o", work / f"{stem}.exe"],
                                   cwd=work, timeout=60, check=True)
                    print(f"PASS {stage} {profile} os.{name} MinGW link", flush=True)


if __name__ == "__main__":
    main()
