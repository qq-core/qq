#!/usr/bin/env python3
"""Only the SDK can opt into a typed hardware implementation."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-intrinsic-") as tmp:
        path = Path(tmp)
        sdk = path / "sdk"
        sdk.mkdir()
        source = path / "main.qq"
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
        for exe in (args.qqc, args.qq):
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


if __name__ == "__main__":
    main()
