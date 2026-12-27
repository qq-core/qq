#!/usr/bin/env python3
"""Check file rename replacement on Windows with both C11 emitters and direct PE."""
from __future__ import annotations

import argparse
import os
from pathlib import Path, PureWindowsPath
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """import std/fs

main() int uses io:
 fs.rename(arg(1),arg(2)) !io: return 1
 0
"""


def run(argv, directory, settings):
    return subprocess.run(argv, cwd=directory, env=settings, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)


def build(argv, directory, settings):
    result = run(argv, directory, settings)
    if result.returncode:
        raise AssertionError((argv, result.returncode, result.stdout, result.stderr))


def rename_status(argv, directory, settings, label, status, before, after):
    result = run([*argv, before, after], directory, settings)
    actual = (result.returncode, result.stdout, result.stderr)
    if actual != (status, b"", b""):
        raise AssertionError((argv[-1], label, actual))


def check_rename(argv, directory, settings):
    source, destination = directory / "source", directory / "destination"

    def expect(label, condition):
        if not condition:
            raise AssertionError((argv[-1], label, "unexpected filesystem state"))

    def rename(label, status, before=source, after=destination):
        rename_status(argv, directory, settings, label, status, before.name, after.name)

    source.write_bytes(b"fresh file")
    rename("new destination", 0)
    expect("new destination", not source.exists() and destination.read_bytes() == b"fresh file")

    source.write_bytes(b"replacement")
    rename("existing file", 0)
    expect("existing file", not source.exists() and destination.read_bytes() == b"replacement")

    rename("missing source", 1)
    expect("missing source", destination.read_bytes() == b"replacement")

    source.write_bytes(b"keep source")
    destination.unlink()
    destination.mkdir()
    entry = destination / "entry"
    entry.write_bytes(b"keep entry")
    rename("file onto directory", 1)
    expect("file onto directory", source.read_bytes() == b"keep source" and entry.read_bytes() == b"keep entry")

    source.unlink()
    rename("move directory", 0, destination, source)
    expect("move directory", not destination.exists() and (source / "entry").read_bytes() == b"keep entry")


def check_extended_rename(argv, directory, settings):
    native = os.name == "nt"
    if native:
        prefix = str(directory)
        if not prefix.startswith("\\\\?\\"):
            prefix = "\\\\?\\UNC\\" + prefix[2:] if prefix.startswith("\\\\") else "\\\\?\\" + prefix
        root = Path(prefix)
    else:
        root = Path(settings["WINEPREFIX"]) / "drive_c"
    with tempfile.TemporaryDirectory(prefix="rename-long-", dir=root) as scratch:
        host = Path(scratch)
        cwd = directory / host.name if native else host
        windows = str(host) if native else rf"\\?\C:\{host.name}"
        components = ("a" * 140, "b" * 140)
        deep = host.joinpath(*components)
        deep.mkdir(parents=True)
        win_deep = PureWindowsPath(windows, *components)
        if len(str(win_deep)) <= 260:
            raise AssertionError("extended rename fixture must exceed MAX_PATH")

        cases = (
            ("extended fresh destination", True, True, False),
            ("extended replacement", True, True, True),
            ("extended source", True, False, False),
            ("extended destination", False, True, False),
        )
        for label, src_long, dst_long, replace in cases:
            src = (deep if src_long else host) / "source"
            dst = (deep if dst_long else host) / "destination"
            src.write_bytes(b"new contents\x00\xff")
            if replace:
                dst.write_bytes(b"old contents")
            before = str(win_deep / src.name) if src_long else src.name
            after = str(win_deep / dst.name) if dst_long else dst.name
            rename_status(argv, cwd, settings, label, 0, before, after)
            if src.exists() or dst.read_bytes() != b"new contents\x00\xff":
                raise AssertionError((argv[-1], label, "unexpected filesystem state"))
            dst.unlink()

        src = deep / "source"
        src.write_bytes(b"keep source")
        missing = win_deep / "missing" / "destination"
        rename_status(argv, cwd, settings, "extended missing parent", 1, str(win_deep / src.name), str(missing))
        if src.read_bytes() != b"keep source" or (deep / "missing").exists():
            raise AssertionError((argv[-1], "extended missing parent", "unexpected filesystem state"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    native = os.name == "nt"
    suffix = ".exe" if native else ""
    parser.add_argument("--stage0", type=Path, default=ROOT / f"target/release/qqc{suffix}")
    parser.add_argument("--selfhost", type=Path, default=ROOT / f"bin/qq{suffix}")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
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
    with tempfile.TemporaryDirectory(prefix="qq_win_rename_") as scratch:
        tmp = Path(scratch).resolve()
        settings = dict(os.environ, QQ_STD=str(args.std.resolve()), QQ_NO_CACHE="1")
        if runner:
            settings.update(WINEDEBUG="-all", WINEARCH="win64")
            settings.setdefault("WINEPREFIX", str(tmp / "wine"))
            build([*runner, "cmd", "/d", "/c", "exit"], tmp, settings)
        source = tmp / "rename.qq"
        source.write_text(PROGRAM, encoding="ascii")
        for route, compiler in (("stage0", args.stage0), ("selfhost", args.selfhost), ("direct", args.selfhost)):
            directory = tmp / route
            directory.mkdir()
            generated, binary = directory / "rename.c", directory / "rename.exe"
            command = [compiler.resolve(), "build", "--release"]
            if route == "direct":
                build([*command, "-t", "x86_64-windows", "--verify-output", "-o", binary, source], directory, settings)
            else:
                build([*command, "-t", "c11", "-o", generated, source], directory, settings)
                build([cc, "-std=c11", "-O2", "-Werror=implicit-function-declaration", generated, "-o", binary],
                      directory, settings)
            check_rename([*runner, binary], directory, settings)
            check_extended_rename([*runner, binary], directory, settings)
            print(f"PASS {route} Windows file rename")


if __name__ == "__main__":
    main()
