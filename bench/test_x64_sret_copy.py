#!/usr/bin/env python3
"""Check that verified x86-64 aggregate returns copy directly to the result."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from direct_host import direct_runner
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-linux"


def program(words):
    fields = ", ".join(f"x+{i}" for i in range(words))
    return f"""\
struct Row: words uint[{words}]

pick(rows const []Row, i uint) Row: rows[i]

pick_status(rows const []Row, i uint, ok bool) Row!badint:
 if !ok: fail badint
 return rows[i]

cleanup(rows []Row, i uint) Row:
 defer:
  rows[i].words[0] += 100
 return rows[i]

check(rows const []Row, i, want uint) Row ens ret.words[0] == want: rows[i]
row(x uint) Row: Row{{words=[{fields}]}}
key(r Row) uint: r.words[0]+17*r.words[{words-1}]

main() uses io:
 rows = [row(11), row(19), row(29)]
 if args_len() == 2:
  print_u(key(pick(rows[..], 3)))
  return
 if args_len() == 3:
  print_u(key(check(rows[..], 1, 0)))
  return
 print_u(key(pick(rows[..], 1)))
 print_u(key(cleanup(rows[..], 0)))
 print_u(rows[0].words[0])
 rows[0] = pick(rows[..], 2)
 print_u(key(rows[0]))
 print_u(key(check(rows[..], 1, 19)))
 hit=pick_status(rows[..], 1, true) !badint {{ row(7) }}
 miss=pick_status(rows[..], 1, false) !badint {{ row(7) }}
 print_u(key(hit))
 print_u(key(miss))
"""


def check_shape(objdump, exe, words):
    syntax = "--x86-asm-syntax=intel" if "llvm" in Path(objdump).name else "-Mintel"
    dis = subprocess.check_output([objdump, "-d", syntax, "--no-show-raw-insn", exe], text=True)
    # The stripped release image emits the declared getter first.
    body = re.search(r"^[0-9a-f]+ <\.text>:\n(.*?^\s*[0-9a-f]+:\s+retq?\b[^\n]*)",
                     dis, re.MULTILINE | re.DOTALL)
    assert body, dis[:1500]
    if words == 4:
        moves = re.findall(r"^\s*[0-9a-f]+:\s+mov(?:sd|ups|dqu)\s+[^\n]*\[", body[1], re.MULTILINE)
        assert 1 <= len(moves) <= 8, body[1]
    else:
        calls = re.findall(r"^\s*[0-9a-f]+:\s+callq?\b", body[1], re.MULTILINE)
        assert len(calls) <= 1, body[1]


def check_case(compiler, objdump, runner, directory, words):
    source = directory / f"row{words}.qq"
    source.write_text(program(words), encoding="utf-8")
    exe = source.with_suffix("")
    receipt = source.with_suffix(".json")
    child_env = dict(os.environ)
    child_env.setdefault("QQ_STD", str(ROOT / "std"))
    subprocess.run([compiler, "build", "--release", "-t", TARGET, "--verify-output",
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
    check_shape(objdump, exe, words)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--objdump", default=_objdump_cmd())
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        raise SystemExit("A native x86-64 Linux or Blink runner is required")
    with tempfile.TemporaryDirectory(prefix="qq-x64-sret-copy-") as directory:
        for words in (4, 17):
            check_case(args.qq.resolve(), args.objdump, runner, Path(directory), words)
    print("x86-64 aggregate returns copy directly and preserve bounds and cleanup")


if __name__ == "__main__":
    main()
