#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Keep double-byte argument text separate from Win64 quoting syntax."""
import argparse
import ntpath
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import require_output, verified_artifact
from emu_smoke import _pe_imports
from test_win_read_dir_dbcs import windows_runner

ROOT = Path(__file__).resolve().parents[1]
COUNT = '''import std/os
main() int uses io: os.argc() as int
'''
SOURCE = r'''import std/io
import std/os
import std/vec

main() int uses io alloc:
 if os.argc()<2: return 1
 if os.argv(1)=="invalid":
  for bad in ["\x83","\x83\""]:
   args=[os.argv(0),"echo",bad,"after"]
   if os.exec(args)!=-1||os.exec_stderr(args)!=-1: return 4
   _=os.capture(args) !exec {continue} !_ {return 5}
   return 6
  return 0
 if os.argv(1)=="launch": return os.exec([os.argv(2),"name"])
 if os.argv(1)=="name":
  io.print(os.argv(0))
  return 0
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
ARGS = ["a ソ", "after", "tab\tソ", '表"b', "a ソ\\", 'a 表\\"b', "a ャ\\", "a ソソ", 'yen ¥" b', "", "last"]


def build(qq, sdk, root, stem, source):
    src = root / f"{stem}.qq"
    src.write_text(source, encoding="ascii")
    programs = []
    for name, flags in (("dev", []), ("release", ["--release"])):
        exe = root / f"echo {stem} {name}.exe"
        raw = subprocess.check_output([qq, "build", "-t", "x86_64-windows", *flags, "--verify-output",
                                       "--receipt", "-", "-o", exe, src], env=dict(os.environ, QQ_STD=str(sdk)),
                                      timeout=60)
        verified_artifact(raw, exe, "x86_64-windows", bool(flags))
        programs.append(exe)
    return programs


def check_counts(counts):
    # argc uses the quote parser without a heap snapshot or a module name.
    unused = {"GetProcessHeap", "HeapAlloc", "HeapFree", "WideCharToMultiByte", "GetModuleFileNameA"}
    for exe in counts:
        imports = set().union(*_pe_imports(exe).values())
        if "GetCommandLineW" not in imports or unused.intersection(imports):
            raise ValueError(f"{exe.name} count-only imports {sorted(imports)}")


def execute(programs, counts, runner, settings):
    # Start with a host-quoted command. Matching bugs in a parent and its
    # child can cancel out if we only check a round trip through the compiler.
    # The second command fits in 32766 UTF-16 units but exceeds 32766 CP932 bytes.
    for args in (ARGS, ["x " + "表" * 17000, "last"]):
        # CP932 maps the yen sign to a backslash after parsing the wide syntax.
        expected = "".join(arg.replace("¥", "\\") + "\n" for arg in args).encode("cp932")
        for exe in counts:
            p = subprocess.run([*runner, exe, *args], env=settings, capture_output=True, timeout=30)
            if (p.returncode, p.stdout, p.stderr) != (len(args) + 1, b"", b""):
                raise RuntimeError(f"{exe.name} expected {len(args) + 1} arguments, got {p.returncode}")
        for exe in programs:
            for mode in ("echo", "exec", "capture"):
                p = subprocess.run([*runner, exe, mode, *args], env=settings, capture_output=True, timeout=30)
                require_output(f"{exe.name} {mode}", p.returncode, p.stdout, p.stderr, expected)
    # Both suffixes exceed 260 bytes. The extra ASCII byte moves a CP932 pair
    # across the buffer boundary. Launch via exec to keep the command line
    # relative even when Wine expands the initial executable path.
    for i, exe in enumerate(programs):
        p = subprocess.run([*runner, exe, "invalid"], env=settings, capture_output=True, timeout=30)
        require_output(f"{exe.name} incomplete CP932 argument", p.returncode, p.stdout, p.stderr)
        directory = exe.parent / ("表" * 64)
        directory.mkdir(exist_ok=True)
        path = directory / ("x" * i + "ソ" * 66 + ".exe")
        shutil.copyfile(exe, path)
        p = subprocess.run([*runner, exe, "launch", ".\\" + path.name], cwd=directory, env=settings,
                           capture_output=True, timeout=30)
        suffix = f"\\{directory.name}\\{path.name}".encode("cp932")
        require_output(f"{exe.name} name", p.returncode, p.stdout[-len(suffix):], p.stderr, suffix)
        if not ntpath.isabs(p.stdout) or b"\0" in p.stdout:
            raise RuntimeError(f"{exe.name} expected an absolute module name")
    print("PASS Win64 CP932 argument parsing, executable name, exec and capture in development and release")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / ("qq.exe" if os.name == "nt" else "qq"))
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--wine", type=Path)
    parser.add_argument("--allow-no-wine", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_args_") as tmp:
        root = Path(tmp)
        qq, sdk = args.qq.resolve(), args.std.resolve()
        programs = build(qq, sdk, root, "args", SOURCE)
        counts = build(qq, sdk, root, "count", COUNT)
        check_counts(counts)
        if (args.allow_no_wine and os.name != "nt" and not args.wine and not shutil.which("wine64")
                and not Path("/usr/lib/wine/wine64").is_file()):
            print("Build only. CP932 execution requires Wine or Windows.")
        else:
            runner, settings, server = windows_runner(root, args.wine)
            try:
                execute(programs, counts, runner, settings)
            finally:
                if server and Path(server).is_file():
                    subprocess.run([server, "-k"], env=settings, capture_output=True, timeout=15)
