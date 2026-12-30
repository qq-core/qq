#!/usr/bin/env python3
"""Check Windows C11 bytes for files and redirected standard streams."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = b"A\r\nB\x1aC\x00D"
PROGRAM = r'''import std/fs
import std/io

const PAYLOAD = "A\r\nB\x1aC\x00D"
main() int!open|read|write uses io alloc:
 mode=arg(1)
 if mode=="copy":
  use data=io.read_stdin()?
  io.write_stdout(data.as_str())?
  io.eprint(data.as_str())
  return 0
 if mode=="stdin"||mode=="stdin-eof":
  use data=io.read_stdin() !read: return 8
  want=if mode=="stdin-eof": "" else: PAYLOAD
  return if data.as_str()==want: 0 else: 7
 if mode=="read":
  data=fs.read_all("raw.in")?
  return if data.as_str()==PAYLOAD: 0 else: 7
 if mode=="append":
  f=fs.open_append("raw.out")?
  f.write_all(PAYLOAD)?
 else:
  fs.write_all("raw.out",PAYLOAD)?
 0
'''


OUTPUT_ONLY = r'''import std/io

main()!write uses io:
 io.write_stdout("out\n\x00\x1a\r\n")?
 io.eprint("err\n\x00\x1a\r\n")
'''


STDOUT_ONLY = r'''import std/io

main() uses io:
 io.println("out\r\n\x00\x1a")
'''
STDERR_ONLY = STDOUT_ONLY.replace("println", "eprintln")
MIXED_OUTPUT = STDOUT_ONLY + ' if arg(1)=="write": io.print("extra")\n'
TRAP_MESSAGE = re.compile(rb"qq trap [^\r\n]+\n(?:[^\r\n]*\n)*")
OUTPUT_PROBES = (
    ("raw", OUTPUT_ONLY, (b"out\n\x00\x1a\r\n", b"err\n\x00\x1a\r\n"), 0),
    ("println", STDOUT_ONLY, (b"out\r\n\x00\x1a\n", b""), 0),
    ("eprintln", STDERR_ONLY, (b"", b"out\r\n\x00\x1a\n"), 0),
    ("println with unrelated write", MIXED_OUTPUT, (b"out\r\n\x00\x1a\n", b""), 0),
    ("print_u", "main() uses io:\n print_u(18446744073709551615)\n", (b"18446744073709551615\n", b""), 0),
    ("print_i", "main() uses io:\n print_i(-42)\n", (b"-42\n", b""), 0),
    ("print_f", "main() uses io:\n print_f(-0.5)\n", (b"-0.5\n", b""), 0),
    ("error", "main()!oops:\n fail oops\n", (b"", b"qq error: oops\n"), 1),
    ("trap", "main():\n assert(false)\n", (b"", TRAP_MESSAGE), 1),
)


def run(argv, tmp, settings, **streams):
    if "input" not in streams:
        streams.setdefault("stdin", subprocess.DEVNULL)
    streams.setdefault("stdout", subprocess.PIPE)
    streams.setdefault("stderr", subprocess.PIPE)
    return subprocess.run(argv, cwd=tmp, env=settings, timeout=60, **streams)


def build(argv, tmp, settings):
    result = run(argv, tmp, settings)
    if result.returncode:
        raise AssertionError((argv, result.returncode, result.stdout, result.stderr))


def check_binary(argv, tmp, settings):
    raw_in, raw_out = tmp / "raw.in", tmp / "raw.out"
    raw_in.write_bytes(PAYLOAD)
    failures = []
    result = run([*argv, "read"], tmp, settings)
    if result.returncode:
        failures.append(("read bytes", result.returncode, result.stderr))
    for mode in ("write", "append"):
        raw_out.write_bytes(b"prefix")
        result = run([*argv, mode], tmp, settings)
        want = (b"prefix" if mode == "append" else b"") + PAYLOAD
        if result.returncode or raw_out.read_bytes() != want:
            failures.append((mode, result.returncode, result.stderr, raw_out.read_bytes(), want))
    return failures


def check_stdin(argv, tmp, settings):
    raw = tmp / "stdin.in"
    raw.write_bytes(PAYLOAD)
    failures = []

    def check(label, mode, status=0, **streams):
        result = run([*argv, mode], tmp, settings, **streams)
        if result.returncode != status or result.stdout or result.stderr:
            failures.append((label, result.returncode, result.stdout, result.stderr, status))

    check("stdin pipe", "stdin", input=PAYLOAD)
    check("stdin EOF", "stdin-eof", input=b"")
    with raw.open("rb") as source:
        check("stdin file", "stdin", stdin=source)
    with raw.open("wb") as source:
        check("stdin read error", "stdin", status=8, stdin=source)
    return failures


def check_output(label, argv, tmp, settings, expected, status=0, **streams):
    failures = []

    def check(mode, rc, output):
        matches = all(
            bool(want.fullmatch(got)) if isinstance(want, re.Pattern) else want == got
            for want, got in zip(expected, output)
        )
        if rc != status or not matches:
            failures.append((label, mode, rc, [data[:96].hex() for data in output]))

    pipes = run(argv, tmp, settings, **streams)
    check("pipes", pipes.returncode, (pipes.stdout, pipes.stderr))
    stdout, stderr = tmp / "stdout.bin", tmp / "stderr.bin"
    with stdout.open("wb") as out, stderr.open("wb") as err:
        files = run(argv, tmp, settings, stdout=out, stderr=err, **streams)
    check("files", files.returncode, (stdout.read_bytes(), stderr.read_bytes()))
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    native = os.name == "nt"
    parser.add_argument("--cc", default="gcc" if native else "x86_64-w64-mingw32-gcc")
    args = parser.parse_args()
    cc = shutil.which(args.cc)
    if cc is None:
        parser.error(f"MinGW C compiler {args.cc!r} was not found")
    runner = []
    if not native:
        wine = Path(shutil.which("wine64") or "/usr/lib/wine/wine64")
        if not wine.is_file():
            parser.error("Wine64 is required when running outside Windows")
        runner = [wine]
    with tempfile.TemporaryDirectory(prefix="qq_win_file_bytes_") as scratch:
        tmp = Path(scratch).resolve()
        env = dict(os.environ, QQ_STD=str(args.std.resolve()), QQ_NO_CACHE="1")
        if runner:
            env.update(WINEDEBUG="-all", WINEARCH="win64")
            env.setdefault("WINEPREFIX", str(tmp / "wine"))
        source, generated, binary = tmp / "fixture.qq", tmp / "fixture.c", tmp / "fixture.exe"
        failures = {}
        data = bytes(range(256)) * 4
        argv = [*runner, binary]
        for name, compiler in (("Stage 0", args.stage0), ("Selfhost", args.selfhost)):
            def compile_probe(program):
                source.write_text(program, encoding="ascii")
                build([compiler.resolve(), "build", "--release", "-t", "c11", "-o", generated, source], tmp, env)
                build([cc, "-std=c11", "-O2", generated, "-o", binary], tmp, env)

            compile_probe(PROGRAM)
            problems = check_binary(argv, tmp, env) + check_stdin(argv, tmp, env)
            problems += check_output("copy", [*argv, "copy"], tmp, env, (data, data), input=data)
            for label, probe, expected, status in OUTPUT_PROBES:
                compile_probe(probe)
                problems += check_output(label, argv, tmp, env, expected, status)
            if problems:
                failures[name] = problems
            else:
                print(f"PASS {name} C11 files and redirected standard streams preserve bytes")
        if failures:
            raise AssertionError(failures)


if __name__ == "__main__":
    main()
