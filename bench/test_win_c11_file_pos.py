#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check sparse file sizes, signed seeks and modification times on both C11 emitters."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import sys
import tempfile

from test_win_c11_fs_bytes import build, run

ROOT = Path(__file__).resolve().parents[1]
FAR = 0x1_0000_0007
SECOND = 1_000_000_000
FIXTURES = (
    (0, -250_000_000),
    (17, -1_250_000_000),
    (0x8000_0007, 0),
    (0x1_0000_0031, 4_102_444_800 * SECOND + 500_000_000),
)
SOURCE = r'''import std/fs

main() int uses io:
 if args_len()!=2: return 90
 path=arg(1)
 f=fs.open(path) !_: return 1
 size=f.size() !_: return 2
 fd_stat=f.stat() !_: return 3
 path_stat=fs.stat(path) !_: return 4
 if fd_stat.mode!=path_stat.mode: return 5
 folder=fs.stat("files/") !_: return 11
 if (folder.mode&0o170000)!=0o040000: return 12
 end=f.seek(0,fs.SEEK_END) !_: return 6
 far=f.seek(0x1_0000_0007,fs.SEEK_SET) !_: return 7
 back=f.seek(-5,fs.SEEK_CUR) !_: return 8
 bad=f.seek(-1,fs.SEEK_SET) !_: 0xffff_ffff_ffff_ffff
 if bad!=0xffff_ffff_ffff_ffff: return 9
 cursor=f.seek(0,fs.SEEK_CUR) !_: return 10
 print_u(size); print_u(fd_stat.size); print_u(path_stat.size); print_u(end)
 print_u(far); print_u(back); print_u(cursor)
 print_i(fd_stat.mtime); print_i(path_stat.mtime)
 0
'''


def check(
    tmp: Path, compilers: tuple[tuple[str, Path], ...], cc: str, runner: list[Path], settings: dict[str, str]
) -> None:
    source = tmp / "position.qq"
    source.write_text(SOURCE, encoding="ascii")
    fixtures = []
    (tmp / "files").mkdir()
    for size, mtime_ns in FIXTURES:
        # Windows path and handle permissions must agree even on an executable suffix.
        suffix = ".exe" if size == 0 else ""
        path = tmp / "files" / f"length-{size}{suffix}"
        with path.open("wb") as file:
            file.truncate(size)
        os.utime(path, ns=(mtime_ns, mtime_ns))
        seconds = mtime_ns // SECOND
        if path.stat().st_mtime_ns // SECOND != seconds:
            raise AssertionError(f"{path}: fixture filesystem lost mtime {mtime_ns} ns")
        fixtures.append((path.relative_to(tmp).as_posix(), size, seconds))

    failures = []
    for name, compiler in compilers:
        for profile, flags in (("dev", []), ("release", ["--release"])):
            generated = tmp / f"{name}-{profile}.c"
            binary = generated.with_suffix(".exe" if runner else ".out")
            build([compiler, "build", *flags, "-t", "c11", "-o", generated, source], tmp, settings)
            build([cc, "-std=c11", "-O2" if flags else "-O0", generated, "-o", binary], tmp, settings)
            for filename, size, seconds in fixtures:
                result = run([*runner, binary, filename], tmp, settings)
                values = (size, size, size, size, FAR, FAR - 5, FAR - 5, seconds, seconds)
                expected = [str(value).encode("ascii") for value in values]
                if result.returncode or result.stderr or result.stdout.splitlines() != expected:
                    failures.append((name, profile, size, result.returncode, result.stdout, result.stderr, expected))
                else:
                    print(f"PASS {name} {profile} size {size}", flush=True)
    if failures:
        for failure in failures:
            print(f"FAIL {failure!r}", file=sys.stderr)
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--cc")
    parser.add_argument("--wine", type=Path)
    parser.add_argument("--linux-control", action="store_true")
    parser.add_argument("--allow-missing", action="store_true")
    args = parser.parse_args()
    if args.linux_control and sys.platform != "linux":
        parser.error("--linux-control requires Linux")
    wine = args.wine or Path(shutil.which("wine64") or "/usr/lib/wine/wine64")
    cc = shutil.which(args.cc or ("cc" if args.linux_control else "x86_64-w64-mingw32-gcc"))
    if cc is None or (not args.linux_control and (sys.platform != "linux" or not wine.is_file())):
        if args.allow_missing:
            print("skip Windows C11 sparse-file checks without Linux, MinGW and Wine64")
            return
        parser.error("Windows C11 sparse-file checks require Linux, MinGW and Wine64")
    compilers = (("stage0", args.stage0.resolve()), ("selfhost", args.selfhost.resolve()))
    settings = dict(os.environ, QQ_STD=str(args.std.resolve()), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-win-c11-file-pos-") as directory:
        tmp = Path(directory).resolve()
        runner = []
        if not args.linux_control:
            settings.update(WINEDEBUG="-all", WINEARCH="win64")
            settings.setdefault("WINEPREFIX", str(tmp / "wine"))
            runner = [wine.resolve()]
            build([*runner, "cmd.exe", "/d", "/c", "exit", "0"], tmp, settings)
        check(tmp, compilers, cc, runner, settings)


if __name__ == "__main__":
    main()
