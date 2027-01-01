#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise C11 Windows process arguments, stream routing and concurrent capture."""
import argparse
import os
from pathlib import Path
import shutil
import tempfile

from direct_host import windows_stderr_matches
from test_win_c11_child import windows_path
from test_win_c11_fs_bytes import build, run

ROOT = Path(__file__).resolve().parents[1]
CHILD = r'''#include <windows.h>
#include <string.h>
#include <wchar.h>

static int send_bytes(DWORD stream, const void *bytes, DWORD len) {
    DWORD n;
    return WriteFile(GetStdHandle(stream), bytes, len, &n, NULL) && n == len;
}

int wmain(int argc, wchar_t **argv) {
    if (argc != 7 || wcscmp(argv[2], L"tab\there") || wcscmp(argv[3], L"end\\\"quote\\") ||
        argv[4][0] || wcscmp(argv[5], L"%PATH% & | *") || wcscmp(argv[6], L"last")) return 10;
    if (!wcscmp(argv[1], L"flood")) {
        unsigned char block[8192];
        for (int stream = 0; stream < 2; stream++) {
            for (int i = 0; i < 16; i++) {
                memset(block, 16 * stream + i, sizeof(block));
                if (!send_bytes(stream ? STD_OUTPUT_HANDLE : STD_ERROR_HANDLE, block, sizeof(block))) return 11;
            }
        }
    } else if (!wcscmp(argv[1], L"binary")) {
        unsigned char input[4];
        DWORD n, pos = 0;
        while (pos < sizeof(input)) {
            if (!ReadFile(GetStdHandle(STD_INPUT_HANDLE), input + pos, sizeof(input) - pos, &n, NULL) || !n) return 12;
            pos += n;
        }
        if (!send_bytes(STD_OUTPUT_HANDLE, input, 4) || !send_bytes(STD_ERROR_HANDLE, "E\n", 2)) return 13;
    } else if (!wcscmp(argv[1], L"out")) {
        if (!send_bytes(STD_OUTPUT_HANDLE, "x", 1)) return 15;
    } else if (!wcscmp(argv[1], L"err")) {
        if (!send_bytes(STD_ERROR_HANDLE, "x", 1)) return 16;
    } else if (wcscmp(argv[1], L"empty")) return 14;
    ExitProcess(0xf1000103u);
}
'''
PARENT = r'''import std/os

const CODE=0xf1000103
const SIZE=16*8192
main() int uses io alloc:
 mode=os.argv(2)
 zero=mode=="out"||mode=="err"
 kind=if mode=="empty"||zero: mode elif mode=="limit"||mode=="flood": "flood" else: "binary"
 args=[os.argv(1),kind,"tab\there","end\\\"quote\\","","%PATH% & | *","last"]
 if mode=="exec": return if os.exec(args)==CODE: 0 else: 20
 if mode=="redirect": return if os.exec_stderr(args)==CODE: 0 else: 21
 if mode=="missing":
  if os.exec(args)!=-1: return 22
  _=os.capture(args) !exec {return 0} !_ {return 23}
  return 24
 cap=if zero||mode=="empty": 0 elif mode=="limit": SIZE-1 else: SIZE
 use out=os.capture(args,cap) !exec {return 25} !io {return 26} !limit {return if zero||mode=="limit": 0 else: 27}
 if out.code!=CODE: return 28
 a=out.stdout.as_str()
 b=out.stderr.as_str()
 if mode=="empty": return if a.len==0&&b.len==0: 0 else: 29
 if mode=="capture": return if a=="A\x00\x1a\n"&&b=="E\n": 0 else: 30
 if mode!="flood"||a.len!=SIZE||b.len!=SIZE: return 31
 for i..SIZE:
  if a[i]!=(16+i/8192) as byte||b[i]!=(i/8192) as byte: return 32
 0
'''


def check(name, runner, exe, child, root, settings):
    payload = b"A\0\x1a\n"
    for mode in ("exec", "redirect", "capture", "flood", "limit", "out", "err", "empty", "missing"):
        program = child + ".missing" if mode == "missing" else child
        p = run([*runner, exe, program, mode], root, settings, input=payload)
        out = payload if mode == "exec" else b""
        err = {"exec": b"E\n", "redirect": payload + b"E\n"}.get(mode, b"")
        if p.returncode or p.stdout != out or not windows_stderr_matches(runner, p.stderr, err):
            raise RuntimeError((name, mode, p.returncode, p.stdout[:64], p.stderr[:160]))
        if p.stderr != err:
            print(f"{name} {mode} Wine teardown {p.stderr[len(err):]!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    native = os.name == "nt"
    parser.add_argument("--cc", default="gcc" if native else "x86_64-w64-mingw32-gcc")
    parser.add_argument("--wine", default=shutil.which("wine64") or "/usr/lib/wine/wine64")
    parser.add_argument("--allow-missing", action="store_true")
    args = parser.parse_args()
    cc = shutil.which(args.cc)
    runner = [] if native else [shutil.which(args.wine)]
    if not cc or None in runner:
        if args.allow_missing:
            print("SKIP Windows C11 process checks need MinGW and native Windows or Wine")
            return
        parser.error("Windows C11 process checks need MinGW and native Windows or Wine")
    with tempfile.TemporaryDirectory(prefix="qq_process_") as tmp:
        root = Path(tmp).resolve()
        settings = dict(os.environ, QQ_STD=str(args.std.resolve()), QQ_NO_CACHE="1")
        if runner:
            settings.update(WINEDEBUG="-all", WINEARCH="win64")
            settings.setdefault("WINEPREFIX", str(root / "wine"))
            build([*runner, "cmd.exe", "/d", "/c", "exit", "0"], root, settings)
        child_c, child = root / "child.c", root / "child with spaces.exe"
        child_c.write_text(CHILD, encoding="ascii")
        build([cc, "-std=c11", "-O2", "-municode", child_c, "-o", child], root, settings)
        source = root / "parent.qq"
        source.write_text(PARENT, encoding="ascii")
        for tool, compiler in (("stage0", args.stage0), ("selfhost", args.selfhost)):
            for profile, flags in (("dev", []), ("release", ["--release"])):
                name = f"{tool}-{profile}"
                generated, exe = root / f"{name}.c", root / f"{name}.exe"
                build([compiler.resolve(), "build", "-t", "c11", *flags, "-o", generated, source], root, settings)
                build([cc, "-std=c11", "-O2" if flags else "-O0", "-Werror=implicit-function-declaration",
                       generated, "-o", exe], root, settings)
                check(name, runner, exe, windows_path(child, native), root, settings)
                print(f"PASS {name} exec, redirect, capture, limits and full exit status")


if __name__ == "__main__":
    main()
