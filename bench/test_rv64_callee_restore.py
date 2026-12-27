#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check RV64 frame restoration, float spills, masked offsets and incoming pointers."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner, unique_fields
from verify_receipts import build_probe, check_receipt_schema, replay_counts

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


# The 9-byte copy splits a local pointer across two words. The call can
# make its result uncertain without changing the original output address.
PACKED = """\
packed struct Record: tag byte,p {ty}const *byte
read(item Record) bool: {read}
apply(out *bool):
 b byte=5
 {body}
 *out=value
main() uses io:
 result=false
 apply(&result)
 print_u(if result: 1 else: 0)
"""


# OR can advance the pointer by at most one extra word regardless of the array's alignment.
MASKED = """\
write(tag uint) uses io mem:
 b uint[8]
 trust:
  p=b.ptr
  c=({expr}) as *uint
  c[0]=42
 print_u(b[1]+b[2])

main() uses io mem:
 write(0)
 write(8)
"""


def cases():
    yield SOURCE, "--release", b"931\n"
    base = "((p as uint)+8)"
    for expr in (f"{base}|(tag&8)", f"(tag&8)|{base}", f"{base}|8"):
        for mode in ("--debug", "--release"):
            yield MASKED.format(expr=expr), mode, b"42\n42\n"
    for ty in ("f32", "f64"):
        for mode in (None, "--release"):
            yield SPILLS.format(ty=ty), mode, b"4\n3\n1\n"
    for ty, read, body in (
        ("", "*item.p==5", "item=Record{p=&b}\n value=read(item)"),
        ("", "*item.p==5", "value=read(Record{p=&b})"),
        ("?", "if p=item.p: *p==5 else: false", "value=read(Record{p=&b})"),
    ):
        for mode in (None, "--release"):
            yield PACKED.format(ty=ty, read=read, body=body), mode, b"1\n"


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

    compiler = args.qq.resolve()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    counts = {"dev": 0, "release": 0}
    with tempfile.TemporaryDirectory(prefix="qq_rv64_callee_restore_") as tmp:
        work = Path(tmp)
        probe = build_probe(compiler, ROOT, work, settings, direct=direct_runner("x86_64-linux", ROOT) == ())
        source, binary, plain = work / "restore.qq", work / "restore", work / "plain"
        for index, (program, mode, expected) in enumerate(cases(), 1):
            source.write_text(program, encoding="utf-8")
            flags = [mode] if mode else []
            profile = "release" if mode == "--release" else "dev"
            label = f"{TARGET} case {index} {profile}"
            build = [compiler, "build", *flags, "-t", TARGET, source]
            subprocess.run([*build, "-o", plain], cwd=ROOT, env=settings, check=True, timeout=60)
            receipt = subprocess.check_output(
                [*build, "--verify-output", "--receipt", "-", "-o", binary], cwd=ROOT, env=settings, timeout=60,
            )
            proof = json.loads(receipt, object_pairs_hook=unique_fields)
            check_receipt_schema(proof, binary, TARGET, True)
            if proof["release"] is not (profile == "release"):
                raise ValueError(f"{label} has the wrong receipt profile")
            if binary.read_bytes() != plain.read_bytes():
                raise ValueError(f"{label}: --verify-output changed the RV64 artifact")
            replay_counts(probe, TARGET, binary, proof)
            result = subprocess.run([*runner, binary], capture_output=True, timeout=15)
            actual = result.returncode, result.stdout, result.stderr
            want = 0, expected, b""
            if actual != want:
                raise ValueError(f"{label} expected {want!r}, got {actual!r}")
            counts[profile] += 1
    print(f"PASS RV64 frame restore with {counts['dev']} dev and {counts['release']} release verifier replays")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
