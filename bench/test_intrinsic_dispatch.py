#!/usr/bin/env python3
"""Check SDK intrinsic signatures and dispatch after renaming the tagged functions."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zlib

from direct_host import direct_runner
from seed_fixture import ROOT, seed_copy
from validate_bins import _objdump_cmd

UTF = "@intrinsic(utf8_valid)\n"
CRC = "@intrinsic(crc32_ieee)\n"
VALID = UTF + "valid(s str) bool: s.len==0\n"
INVALID = (
    "@intrinsic(test_thread) _thread() uint: 0",
    "@intrinsic(f32_sqrt) root(x f64) f64: x",
    "@intrinsic(f64_abs) mag(x f32) f64: x as f64",
    "@intrinsic(bits64) bits(x uint) uint: x",
    "@intrinsic(utf8)\nvalid(s str) bool: true",
    "@intrinsic(utf8_valid,crc32_ieee)\nvalid(s str) bool: true",
    UTF + "struct Record: id uint",
    UTF + "valid<T>(s str) bool: true",
    "struct Record: id uint\n" + UTF + "Record.valid(s str) bool: true",
    UTF + "valid(s str): true",
    UTF + "valid(s str) uint: 0",
    UTF + "valid(s bytes) bool: true",
    UTF + 'valid(s str="") bool: true',
    UTF + "valid(s str) bool!bad: true",
    UTF + "valid(s str) bool req s.len>0: true",
    UTF + "valid(s str) bool uses io: true",
    "_write(s str) bool {puts(s);true}\n" + UTF + "_valid(s str) bool: _write(s)",
    UTF + "valid(s str) bool {puts(s);true}",
    CRC + "fold(c word,s str) uint: 0",
    CRC + "fold(c uint,s str) word: 0",
    CRC + "fold(s str,c uint) uint: c",
)
DATA = "123456789" * 29
ORDINARY = r"""
_crc32_str(c uint,s str) uint:
 v=crc32_u8(c as word,0)
 v=crc32_u32(v,0)
 (crc32_u64(v,0) as uint)+s.len
measure(s str) uint: _crc32_str(0,s)
"""


def check_attrs(qq, qqc, path):
    sdk = path / "sdk"
    sdk.mkdir()
    source = path / "attrs.qq"
    module = sdk / "sample.qq"
    env = dict(os.environ, QQ_STD=str(sdk), QQ_NO_CACHE="1")
    messages = {}
    first = [("E012", 1, 1)]
    second = [("E012", 2, 1)]
    cases = [(code, second if "\n" in code.partition("@")[0] else first) for code in INVALID]
    for tag in (UTF, "@intrinsic(bad)\n"):
        cases.append(("@non_exhaustive\n" + tag + "enum Kind: yes, no", first))
    for tag in ("@intrinsic", "@intrinsic()", "@intrinsic(utf8_valid, crc32_ieee)"):
        cases.append((tag + "\nf(s str) bool: true\ng() uint: 0", first))
    cases.append(("@intrinsic(bad)\n@intrinsic()\nf(s str) bool: true", first + second))
    cases.append((UTF + VALID, second))
    cases.append((UTF + "fn .valid(s str) bool: true", [("E011", 2, 4), *first]))
    cases.append((VALID, first))
    for exe in (qqc, qq):
        source.write_text("import std/sample\nmain(): _=0\n")
        module.write_text(VALID + CRC + "fold(c usize,s str) u64: c/4\n")
        subprocess.run([exe, "check", source], env=env, check=True)
        for code, expected in cases:
            if code == VALID:
                source.write_text(VALID + "main(): _=0\n")
            else:
                module.write_text(code + "\n")
            result = subprocess.run([exe, "check", "--json", source], env=env, capture_output=True, text=True)
            errors = json.loads(result.stdout).get("errors", [])
            locations = [(e["code"], e["line"], e["col"]) for e in errors]
            if result.returncode != 1 or locations != expected or any("fix" in e for e in errors):
                raise AssertionError((exe, code, errors, result.stderr))
            actual = [e["msg"] for e in errors]
            if actual != messages.setdefault(code, actual):
                raise AssertionError((exe, code, actual, messages[code]))
    print(f"PASS both compilers agree on {len(cases)} intrinsic cases and accept valid SDK functions")


def check(qq, qqc, root):
    objdump = _objdump_cmd()
    sdk = root / "std"
    shutil.copytree(ROOT / "std", sdk)
    text = sdk / "str.qq"
    crc = sdk / "bytes.qq"
    text.write_text(text.read_text().replace("is_utf8(", "valid(") + '\nis_utf8(s str) bool: s=="\\xff"\n')
    crc.write_text(crc.read_text().replace("_crc32_str(", "_fold(") + ORDINARY)
    math = sdk / "math.qq"
    math.write_text(math.read_text().replace("sqrt(", "root(").replace("sqrt_f32(", "root32(")
                    + "\nsqrt(x f64) f64: umulh(x as uint,0x1ff7_5800_0000_0000) as f64\n"
                    + "sqrt_f32(x f32) f32: sqrt(x as f64) as f32\n")
    settings = dict(os.environ, QQ_STD=str(sdk), QQ_NO_CACHE="1")
    source = root / "main.qq"
    for live in (False, True):
        valid, fold = ("valid", "crc32") if live else ("is_utf8", "measure")
        fn, single, answer = ("root", "root32", 3) if live else ("sqrt", "sqrt_f32", 1)
        expected = zlib.crc32(DATA.encode()) if live else len(DATA)
        source.write_text(f"""import std/bytes
import std/str
import std/math
main() int uses io:
 s=arg(1)
 if str.{valid}(s)==str.{valid}("\\xff")||str.{valid}(s)!={str(live).lower()}: return 1
 if bytes.{fold}(s)!={expected}: return 2
 x=(s[8]-'0') as f64
 if math.{fn}(x)!={answer}||math.{single}(x as f32)!={answer}: return 3
 0
""")
        for exe in (qqc, qq):
            out = root / "program.c"
            subprocess.run([exe, "build", "--release", "-t", "c11", "-o", out, source], env=settings, check=True)
            code = out.read_text()
            for op in ("_qq_crc32_pclmul(", "__builtin_sqrt(", "__builtin_sqrtf("):
                if (op in code) != live:
                    raise AssertionError((exe.name, op, live))
        for target in ("x86_64-linux", "aarch64-linux"):
            out = root / target
            cmd = [qq, "build", "--release", "--verify-output", "-t", target, "-o", out, source]
            subprocess.run(cmd, env=settings, check=True)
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
        root = Path(td)
        qq = args.qq.resolve()
        qqc = seed_copy(root / "seed", args.qqc)
        check_attrs(qq, qqc, root)
        check(qq, qqc, root)
