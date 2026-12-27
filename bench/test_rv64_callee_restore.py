#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check RV64 frame restoration and float spills across calls."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner
from verify_output import check_receipt_schema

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

# A call between float spills and a global write must preserve the distinction
# between array elements and pointers into the frame.
SPILLS = """\
mut seen=0

add(x,y {ty}) uses io state:
 a {ty}[2]
 a[0]=x
 a[0]+=y
 a[1]=x
 a[1]*=y
 print_u(a[0] as uint)
 seen++
 print_u(a[1] as uint)

main() uses io state:
 add(args_len() as {ty},3.0)
 print_u(seen)
"""


def cases():
    yield SOURCE, True, b"931\n"
    for ty in ("f32", "f64"):
        for release in (False, True):
            yield SPILLS.format(ty=ty), release, b"4\n3\n1\n"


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
        source, binary, plain = work / "restore.qq", work / "restore", work / "plain"
        for program, release, expected in cases():
            source.write_text(program, encoding="utf-8")
            flags = ["--release"] if release else []
            build = [args.qq.resolve(), "build", *flags, "-t", TARGET, source]
            subprocess.run([*build, "-o", plain], cwd=ROOT, env=settings, check=True, timeout=60)
            receipt = subprocess.check_output(
                [*build, "--verify-output", "--receipt", "-", "-o", binary], cwd=ROOT, env=settings, timeout=60,
            )
            proof = json.loads(receipt)
            check_receipt_schema(proof, binary, TARGET, True)
            assert proof["release"] is release, proof
            assert binary.read_bytes() == plain.read_bytes(), "--verify-output changed the RV64 artifact"
            result = subprocess.run([*runner, binary], capture_output=True, check=True, timeout=15)
            assert (result.stdout, result.stderr) == (expected, b""), (program, release, result)
    print("PASS verified RV64 early return and float spills across calls")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
