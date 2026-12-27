#!/usr/bin/env python3
"""Verify release x64 conditional moves for disjoint counters and gzip bounds."""
import argparse
import gzip
import hashlib
import json
import os
import random
import string
import subprocess
import tempfile
from pathlib import Path

from direct_host import direct_runner

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """\
import std/gzip_enc
import std/io
import std/os

main() int uses io alloc:
    use z = gzip_enc.compress_str(os.argv(1)) !_: return 1
    io.print(z.as_str())
    0
"""


LITERAL_PROGRAM = """\
import std/gzip_enc
import std/io

main() uint uses io alloc:
    z = gzip_enc.compress_str("hello world") !_: return 1
    io.println(f"{z.len}")
    0
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    runner = direct_runner("x86_64-linux", ROOT)
    if runner is None:
        raise RuntimeError("an x86_64-linux runner is required")
    qq = args.qq.resolve()
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")

    def run(*command):
        return subprocess.run(command, cwd=ROOT, env=env, capture_output=True, timeout=90)

    def checked(*command):
        result = run(*command)
        if result.returncode:
            raise RuntimeError(result.stderr.decode(errors="replace") or result.stdout.decode(errors="replace"))
        return result.stdout

    build = (qq, "build", "--release", "-t", "x86_64-linux")

    def verify(src, exe):
        receipt = exe.with_suffix(".json")
        checked(*build, "--verify-output", "--receipt", receipt, "-o", exe, src)
        meta = json.loads(receipt.read_text(encoding="utf-8"))
        assert meta["backend_verified"] is True and meta["verified_instructions"] > 0, meta
        assert meta["artifact_sha256"] == hashlib.sha256(exe.read_bytes()).hexdigest(), meta

    with tempfile.TemporaryDirectory(prefix="qq_x64_verify_cmov_") as tmp:
        work = Path(tmp)
        counters, probe = work / "counters.qq", work / "counters"
        counters.write_text("""main() uses io:
 xs uint[5]=[0,2147483648,15,16,18]
 a=0;b=0
 for x in xs:
  if 2147483649>x>2147483647: a++
  elif 13<=x<20: b++
 print_u(a);print_u(b)
""", encoding="utf-8")
        verify(counters, probe)
        assert checked(*runner, probe) == b"1\n3\n"

        literal_src, literal_exe = work / "literal.qq", work / "literal"
        literal_src.write_text(LITERAL_PROGRAM, encoding="utf-8")
        verify(literal_src, literal_exe)
        assert checked(*runner, literal_exe) == b"31\n"

        src, ref, exe = (work / f for f in ("gzip.qq", "plain", "verified"))
        src.write_text(PROGRAM, encoding="utf-8")
        checked(*build, "-o", ref, src)
        verify(src, exe)
        assert exe.read_bytes() == ref.read_bytes(), "verification changed the executable"
        sample = "".join(random.Random(1729).choices(string.ascii_letters, k=16_384))
        for data in ("hello world", sample):
            stream = checked(*runner, exe, data)
            assert gzip.decompress(stream) == data.encode("ascii"), "gzip round trip failed"
            if data == sample:
                assert stream[3] == 0 and (stream[10] >> 1) & 3 == 2, "expected a dynamic Huffman block"
    checked(qq, "test", "-t", "native", "selfhost/src/verify_mc_x64_cmov_test.qq")
    print("PASS x64 conditional move bounds and verified gzip output")


if __name__ == "__main__":
    main()
