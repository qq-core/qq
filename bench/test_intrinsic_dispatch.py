#!/usr/bin/env python3
"""A live SDK tag selects the hardware path even if the original name still exists."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zlib

from direct_host import direct_runner
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
DATA = "123456789" * 29
ORDINARY = r"""
_crc32_str(c uint,s str) uint:
 v=crc32_u8(c as word,0)
 v=crc32_u32(v,0)
 (crc32_u64(v,0) as uint)+s.len
measure(s str) uint: _crc32_str(0,s)
"""


def check(qq, qqc, root):
    objdump = _objdump_cmd()
    sdk = root / "std"
    shutil.copytree(ROOT / "std", sdk)
    text = sdk / "str.qq"
    crc = sdk / "bytes.qq"
    text.write_text(text.read_text().replace("is_utf8(", "valid(") + '\nis_utf8(s str) bool: s=="\\xff"\n')
    crc.write_text(crc.read_text().replace("_crc32_str(", "_fold(") + ORDINARY)
    settings = dict(os.environ, QQ_STD=str(sdk), QQ_NO_CACHE="1")
    source = root / "main.qq"
    for live in (False, True):
        valid, fold = ("valid", "crc32") if live else ("is_utf8", "measure")
        expected = zlib.crc32(DATA.encode()) if live else len(DATA)
        source.write_text(f"""import std/bytes
import std/str
main() int uses io:
 s=arg(1)
 if str.{valid}(s)==str.{valid}("\\xff")||str.{valid}(s)!={str(live).lower()}: return 1
 if bytes.{fold}(s)!={expected}: return 2
 0
""")
        for exe in (qqc, qq):
            out = root / "program.c"
            subprocess.run([exe, "build", "--release", "-t", "c11", "-o", out, source], env=settings, check=True)
            if ("_qq_crc32_pclmul(" in out.read_text()) != live:
                raise AssertionError((exe.name, "CRC-32 helper", live))
        for target in ("x86_64-linux", "aarch64-linux"):
            out = root / target
            subprocess.run([qq, "build", "--release", "--verify-output", "-t", target, "-o", out, source], env=settings, check=True)
            if Path(objdump).name.startswith("llvm-objdump"):
                asm = subprocess.check_output([objdump, "-d", out], text=True)
                op = "\tpclmul" if target == "x86_64-linux" else "\ttbl"
                if (op in asm) != live:
                    raise AssertionError((target, op, live))
            else:
                print(f"SKIP {target} instruction check (no llvm-objdump)")
            runner = direct_runner(target, ROOT)
            if runner is not None:
                subprocess.run([*runner, out, DATA], check=True)
            else:
                print(f"SKIP {target} execution (no runner)")
    print("PASS ordinary SDK functions and renamed intrinsics")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-intrinsic-dispatch-") as td:
        check(args.qq.resolve(), args.qqc.resolve(), Path(td))
