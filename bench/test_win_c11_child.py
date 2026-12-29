#!/usr/bin/env python3
"""Verify Windows C11 child arguments, binary pipes, waits and termination."""
from __future__ import annotations

import argparse
import os
from pathlib import Path, PureWindowsPath
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CHILD = r"""
#include <windows.h>
#include <wchar.h>

int wmain(int argc, wchar_t **argv) {
    if (argc != 5 || wcscmp(argv[0], L"custom argv zero") ||
        wcscmp(argv[1], L"text with spaces \u03b2") ||
        wcscmp(argv[2], L"end\\\"quote\\") || argv[3][0] || wcscmp(argv[4], L"tail"))
        return 17;
    if (GetFileAttributesW(L"child.tag") == INVALID_FILE_ATTRIBUTES) return 18;
    HANDLE in = GetStdHandle(STD_INPUT_HANDLE);
    unsigned char data[4];
    DWORD n;
    if (!ReadFile(in, data, 1, &n, NULL) || n != 1 || data[0] != 26) return 19;
    if (ReadFile(in, data, 1, &n, NULL) ? n != 0 : GetLastError() != ERROR_BROKEN_PIPE)
        return 20;
    const unsigned char out[] = {65, 10, 26, 66};
    const unsigned char err[] = {67, 10, 26, 68};
    if (!WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), out, sizeof(out), &n, NULL) ||
        n != sizeof(out)) return 21;
    if (!WriteFile(GetStdHandle(STD_ERROR_HANDLE), err, sizeof(err), &n, NULL) ||
        n != sizeof(err)) return 22;
    return 259;
}
"""
PARENT = r"""import std/_child_proc as child

probe(exe,cwd str,stop bool) int uses io alloc sync:
 args=["custom argv zero","text with spaces β","end\\\"quote\\","","tail"]
 proc,input,out,err=child.start(exe,args,cwd) !unavailable {return 91} !io {return 92}
 defer proc.close()
 defer out.close()
 defer err.close()
 first=proc.wait(0) !_ {input.close();return 93}
 if first!=none {input.close();return 94}
 if stop:
  proc.terminate(37) !_ {input.close();return 95}
  input.close()
  status=proc.wait(5000) !_ {return 96}
  return if status!=none&&(status??0)==37: 0 else: 97
 b byte[1]=[26]
 n=input.write(b[..]) !_ {input.close();return 98}
 input.close()
 if n!=1: return 99
 status=proc.wait(5000) !_ {return 100}
 if status==none||(status??0)!=259: return 101
 a byte[8]
 got=out.read_into(a[..]) !_ {return 102}
 if got!=4||a[0]!=65||a[1]!=10||a[2]!=26||a[3]!=66: return 103
 got=out.read_into(a[..]) !_ {return 104}
 if got!=0: return 105
 got=err.read_into(a[..]) !_ {return 106}
 if got!=4||a[0]!=67||a[1]!=10||a[2]!=26||a[3]!=68: return 107
 got=err.read_into(a[..]) !_ {return 108}
 if got!=0: return 109
 0

main() int uses io alloc sync:
 exe=arg(1)
 cwd=arg(2)
 status=probe(exe,cwd,false)
 if status!=0: return status
 probe(exe,cwd,true)
"""


def run(argv, work, settings):
    return subprocess.run(argv, cwd=work, env=settings, stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=60)


def build(argv, work, settings):
    result = run(argv, work, settings)
    if result.returncode:
        raise AssertionError((argv, result.returncode, result.stdout, result.stderr))


def windows_path(path, native):
    if native:
        return str(path)
    return str(PureWindowsPath("Z:/", *path.parts[1:]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    native = os.name == "nt"
    parser.add_argument("--cc", default="gcc" if native else "x86_64-w64-mingw32-gcc")
    if not native:
        parser.add_argument("--wine", default=shutil.which("wine64") or "/usr/lib/wine/wine64")
    args = parser.parse_args()
    cc = shutil.which(args.cc)
    if cc is None:
        parser.error(f"MinGW compiler {args.cc!r} was not found")
    runner = [] if native else [shutil.which(args.wine)]
    if runner and runner[0] is None:
        parser.error("Wine64 is required outside Windows")

    with tempfile.TemporaryDirectory(prefix="qq_win_child_") as scratch:
        work = Path(scratch).resolve()
        settings = dict(os.environ, QQ_STD=str(args.std.resolve()), QQ_NO_CACHE="1")
        if runner:
            settings.update(WINEDEBUG="-all", WINEARCH="win64")
            settings.setdefault("WINEPREFIX", str(work / "wine"))
            build([*runner, "cmd.exe", "/d", "/c", "exit", "0"], work, settings)
        child_c, child_exe = work / "child.c", work / "child with spaces.exe"
        parent_qq = work / "parent.qq"
        cwd = work / "working dir"
        cwd.mkdir()
        (cwd / "child.tag").touch()
        child_c.write_text(CHILD, encoding="ascii")
        parent_qq.write_text(PARENT, encoding="utf-8")
        build([cc, "-std=c11", "-O2", "-municode", child_c, "-o", child_exe], work, settings)
        child_args = [windows_path(child_exe, native), windows_path(cwd, native)]
        failures = []
        for label, compiler in (("Stage 0", args.stage0), ("Selfhost", args.selfhost)):
            for mode in ("-O0", "--release"):
                parent_c, parent_exe = work / "parent.c", work / "parent.exe"
                build([compiler.resolve(), "build", "-t", "c11", mode, "-o", parent_c, parent_qq],
                      work, settings)
                build([cc, "-std=c11", "-O2", parent_c, "-o", parent_exe], work, settings)
                result = run([*runner, parent_exe, *child_args], work, settings)
                if result.returncode or result.stdout or result.stderr:
                    failures.append((label, mode, result.returncode, result.stdout, result.stderr))
                else:
                    print(f"PASS {label} {mode} child arguments, binary pipes, waits and termination")
        if failures:
            raise AssertionError(failures)


if __name__ == "__main__":
    main()
