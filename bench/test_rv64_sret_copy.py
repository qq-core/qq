#!/usr/bin/env python3
"""Check that verified RV64 aggregate returns copy directly to the result."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from direct_host import direct_runner
from test_x64_sret_copy import program
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
TARGET = "riscv64-linux"


def check_copy_calls(objdump, exe):
    dis = subprocess.check_output([objdump, "-d", "--no-show-raw-insn", exe], text=True)
    # Both return forms declare the getter as the first emitted function.
    body = re.search(r"^[0-9a-f]+ <\.text>:\n(.*?^\s*[0-9a-f]+:\s+ret\b[^\n]*)",
                     dis, re.MULTILINE | re.DOTALL)
    assert body, dis[:1500]
    calls = re.findall(r"^\s*[0-9a-f]+:\s+jalr?\b", body[1], re.MULTILINE)
    assert len(calls) == 1, body[1]


def check_case(compiler, objdump, runner, directory, words, explicit):
    source = directory / f"row{words}-{explicit}.qq"
    code = program(words)
    if explicit:
        code = code.replace("Row: rows[i]", "Row:\n return rows[i]", 1)
    source.write_text(code, encoding="utf-8")
    exe = source.with_suffix("")
    receipt = source.with_suffix(".json")
    child_env = dict(os.environ)
    child_env.setdefault("QQ_STD", str(ROOT / "std"))
    subprocess.run([compiler, "build", "--release", "--strip-traps", "-t", TARGET, "--verify-output",
                    "--receipt", receipt, "-o", exe, source], check=True, env=child_env, timeout=30)
    data = json.loads(receipt.read_text())
    assert data["backend_verified"] and data["artifact_sha256"] == hashlib.sha256(exe.read_bytes()).hexdigest(), data

    def key(x):
        return x + 17 * (x + words - 1)

    expected = "".join(f"{n}\n" for n in (key(19), key(11), 111, key(29), key(19), key(19), key(7))).encode()
    assert subprocess.check_output([*runner, exe], timeout=10) == expected
    for args, trap in ((["bounds"], b"05"), (["bad", "contract"], b"03")):
        run = subprocess.run([*runner, exe, *args], capture_output=True, timeout=10)
        assert (run.returncode, run.stdout, run.stderr) == (1, b"", b"qq trap 0x" + trap + b"\n"), run
    if words > 4:
        check_copy_calls(objdump, exe)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--objdump", default=_objdump_cmd())
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        raise SystemExit("Native RV64 Linux or qemu-riscv64 is required")
    with tempfile.TemporaryDirectory(prefix="qq-rv64-sret-copy-") as directory:
        for words in (1, 2, 3, 4, 5, 17):
            for explicit in (False, True):
                check_case(args.qq.resolve(), args.objdump, runner, Path(directory), words, explicit)
    print("RV64 aggregate returns copy directly and preserve bounds and cleanup")


if __name__ == "__main__":
    main()
