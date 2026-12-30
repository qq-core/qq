#!/usr/bin/env python3
"""Check conditional bindings and the aggregate result path on direct ARM64."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from direct_host import direct_runner, require_output, verified_artifact
from test_x64_cond_bind import SOURCE
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]


def check_payload(binary, target):
    tool = shutil.which("aarch64-linux-gnu-objdump") if target.endswith("-linux") else None
    asm = subprocess.check_output([tool or _objdump_cmd(), "-d", "--no-show-raw-insn", binary], text=True, timeout=30)
    ops = re.findall(r"(?m)^[ \t]*[0-9a-f]+:[ \t]*([^\n]+)", asm)
    calls = [i for i, op in enumerate(ops) if re.match(r"bl\s+.*<_?parcel>$", op)]
    if len(calls) != 1:
        raise RuntimeError(f"expected one call to parcel, found {len(calls)}")
    tail = ops[calls[0] + 1:calls[0] + 4]
    # The 104-byte record stays at the address returned in X0 across the tag test.
    tag = re.fullmatch(r"ldrb\s+w(\d+),\s*\[x0,\s*#(?:104|0x68)\]", tail[0]) if len(tail) == 3 else None
    if (not tag or tag[1] == "0" or not re.match(rf"cbz\s+x{tag[1]},", tail[1])
            or not re.match(r"ldp\s+.*\[x0\]", tail[2])):
        raise RuntimeError(f"expected tag, branch and payload load from the result address, got {tail}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    target = "aarch64" if direct_runner("aarch64", ROOT) is not None else "aarch64-linux"
    runner = direct_runner(target, ROOT)
    if runner is None:
        print("SKIP conditional bindings require an ARM64 runner")
        return
    with tempfile.TemporaryDirectory(prefix="qq_a64_bind_") as temp:
        source, exe, receipt = (Path(temp) / name for name in ("bind.qq", "bind", "bind.json"))
        source.write_text(SOURCE, encoding="utf-8")
        env = dict(os.environ, QQ_STD=str(ROOT / "std"))
        subprocess.run([args.qq.resolve(), "build", "--release", "-g", "-t", target, "--verify-output",
                        "--receipt", receipt, "-o", exe, source], cwd=ROOT, env=env,
                       check=True, timeout=60)
        verified_artifact(receipt.read_bytes(), exe, target, True)
        result = subprocess.run([*runner, exe], capture_output=True, timeout=30)
        require_output("conditional bindings", result.returncode, result.stdout, result.stderr, b"bindings ok\n")
        check_payload(exe, target)
        print("PASS ARM64 conditional bindings preserve aggregate results and cleanup")


if __name__ == "__main__":
    main()
