#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check that an RV64 early return restores the saved frame."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner

ROOT = Path(__file__).resolve().parents[1]
TARGET = "riscv64-linux"
SOURCE = """\
import std/mem
import std/io
struct Zero:
exchange<T>(dst *T,val T) T:
 if T.size==0: return val
 trust:
  slot=dst as *mem.Uninit<T>
  old=slot.take()
  slot.write(val)
  old
main() uses io:
 a=Zero{}
 _=exchange(&a,Zero{})
 print_u(931)
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        if args.require_emu:
            parser.error("RV64 execution is required")
        print(f"SKIP {TARGET} runner is unavailable")
        return 0

    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq_rv64_callee_restore_") as tmp:
        work = Path(tmp)
        source, binary, receipt = work / "restore.qq", work / "restore", work / "receipt.json"
        source.write_text(SOURCE, encoding="utf-8")
        subprocess.run(
            [args.qq.resolve(), "build", "--release", "-t", TARGET, "--verify-output",
             "--receipt", receipt, "-o", binary, source],
            cwd=ROOT, env=settings, check=True, timeout=60,
        )
        proof = json.loads(receipt.read_text())
        assert proof["backend_verified"] and proof["release"] and proof["target"] == TARGET, proof
        assert proof["verified_instructions"] > 0, proof
        assert proof["artifact_sha256"] == hashlib.sha256(binary.read_bytes()).hexdigest(), proof
        result = subprocess.run([*runner, binary], capture_output=True, check=True, timeout=15)
        assert (result.stdout, result.stderr) == (b"931\n", b""), result
    print("PASS verified RV64 early return")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
