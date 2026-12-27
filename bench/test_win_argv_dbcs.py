#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Keep double-byte argument text separate from Win64 quoting syntax."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from test_win_read_dir_dbcs import windows_runner

ROOT = Path(__file__).resolve().parents[1]
SOURCE = r'''import std/io
import std/os
import std/vec

main() int uses io alloc:
 if os.argc()<2: return 1
 if os.argv(1)=="echo":
  for i in 2..os.argc(): io.println(os.argv(i))
  return 0
 use args=vec.with_cap<str>(os.argc())
 args.push(os.argv(0))
 args.push("echo")
 for i in 2..os.argc(): args.push(os.argv(i))
 if os.argv(1)=="exec": return os.exec(args.as_slice())
 out=os.capture(args.as_slice()) !_: return 2
 if out.stderr.len!=0: return 3
 io.print(out.stdout.as_str())
 out.code
'''
# ソ and 表 end in 0x5c. The last byte of ャ looks like another lead byte.
ARGS = ["a ソ", "after", '表"b', "a ソ\\", 'a 表\\"b', "a ャ\\", "a ソソ", 'yen ¥" b', "", "last"]


def build(qq, sdk, root):
    src = root / "args.qq"
    src.write_text(SOURCE, encoding="ascii")
    programs = []
    for name, flags in (("dev", []), ("release", ["--release"])):
        exe = root / f"echo args {name}.exe"
        raw = subprocess.check_output([qq, "build", "-t", "x86_64-windows", *flags, "--verify-output",
                                       "--receipt", "-", "-o", exe, src], env=dict(os.environ, QQ_STD=str(sdk)),
                                      timeout=60)
        meta = json.loads(raw)
        assert meta["target"] == "x86_64-windows" and meta["backend_verified"] is True, meta
        assert meta["release"] is bool(flags), meta
        assert meta["artifact_sha256"] == hashlib.sha256(exe.read_bytes()).hexdigest(), meta
        programs.append(exe)
    return programs


def execute(programs, runner, settings):
    # Start with a host-quoted command. Matching bugs in a parent and its
    # child can cancel out if we only check a round trip through the compiler.
    # The second command fits in 32766 UTF-16 units but exceeds 32766 CP932 bytes.
    for args in (ARGS, ["x " + "表" * 17000, "last"]):
        # CP932 maps the yen sign to a backslash after parsing the wide syntax.
        expected = "".join(arg.replace("¥", "\\") + "\n" for arg in args).encode("cp932")
        for exe in programs:
            for mode in ("echo", "exec", "capture"):
                p = subprocess.run([*runner, exe, mode, *args], env=settings, capture_output=True, timeout=30)
                assert (p.returncode, p.stdout, p.stderr) == (0, expected, b""), (
                    exe, mode, p.returncode, len(p.stdout), len(expected), p.stderr[:200])
    print("PASS Win64 CP932 argument parsing, exec and capture in development and release")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / ("qq.exe" if os.name == "nt" else "qq"))
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--wine", type=Path)
    parser.add_argument("--allow-no-wine", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_args_") as tmp:
        root = Path(tmp)
        programs = build(args.qq.resolve(), args.std.resolve(), root)
        if (args.allow_no_wine and os.name != "nt" and not args.wine and not shutil.which("wine64")
                and not Path("/usr/lib/wine/wine64").is_file()):
            print("Build only. CP932 execution requires Wine or Windows.")
        else:
            runner, settings, server = windows_runner(root, args.wine)
            try:
                execute(programs, runner, settings)
            finally:
                if server and Path(server).is_file():
                    subprocess.run([server, "-k"], env=settings, capture_output=True, timeout=15)
