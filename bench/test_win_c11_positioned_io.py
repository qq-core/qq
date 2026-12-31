#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check Windows C11 positioned reads and writes against sparse files."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import sys
import tempfile

from test_win_c11_fs_bytes import build

ROOT = Path(__file__).resolve().parents[1]
FAR = 0x1_0000_0003

READ = r'''import std/fs

const FAR=0x1_0000_0003
main() int uses io alloc mem:
 f=fs.open("position.bin") !open: return 1
 _=f.seek(1,fs.SEEK_SET) !io: return 2
 data byte[5]
 for i..5: data[i]='?'
 short=false
 f.pread_exact(data[..],FAR+1) !eof {short=true} !_ {return 3}
 if !short||(data[..] as str)!="cd???": return 4
 distant=f.pread(data[..1],FAR+3) !read: return 5
 if distant!=0||data[0]!='c': return 6
 pos=f.seek(0,fs.SEEK_CUR) !io: return 7
 if pos!=1: return 8
 n=f.read_into(data[..1]) !read: return 9
 if n!=1||data[0]!='b': return 10
 f.close()
 limited=false
 _=fs.read_limit("position.bin",3) !limit {limited=true} !_ {return 11}
 if !limited: return 12
 trust:
  fd=open_fd("position.bin",0,0)
  if fd<0: return 13
  wide=0x1_0000_0000+(fd as uint)
  if pread_fd(wide,data.ptr,1,0)!=-1: return 14
  if pread_fd(fd as uint,data.ptr,0,0x8000_0000_0000_0000)!=-1: return 15
  if close_fd(fd as uint)!=0: return 16
  if pread_fd(fd as uint,data.ptr,1,0)!=-1: return 17
 0
'''

WRITE = r'''import std/fs

const FAR=0x1_0000_0003
main() int uses io mem:
 f=fs.open_rw("position.bin") !open: return 1
 _=f.seek(2,fs.SEEK_SET) !io: return 2
 f.pwrite_all("WX",FAR+1) !write: return 3
 pos=f.seek(0,fs.SEEK_CUR) !io: return 4
 if pos!=2: return 5
 data byte[1]
 n=f.read_into(data[..]) !read: return 6
 if n!=1||data[0]!='c': return 7
 f.close()
 r=fs.open("position.bin") !open: return 8
 rejected=false
 r.pwrite_all("!",0) !write: rejected=true
 if !rejected: return 9
 r.close()
 a=fs.open_append("position.bin") !open: return 10
 rejected=false
 a.pwrite_all("!",1) !write: rejected=true
 if !rejected: return 11
 a.close()
 w=fs.create("created.bin") !open: return 12
 w.pwrite_all("ok",0) !write: return 13
 pos=w.seek(0,fs.SEEK_CUR) !io: return 14
 if pos!=0: return 15
 trust:
  fd=open_fd("position.bin",5,0)
  if fd<0: return 16
  if sys_fs_lock_range(fd,4,0,1)!=0: return 21
  wide=0x1_0000_0000+(fd as uint)
  if pwrite_fd(wide,"!".ptr,1,0)!=-1: return 17
  if pwrite_fd(fd as uint,"!".ptr,0,0x8000_0000_0000_0000)!=-1: return 18
  if close_fd(fd as uint)!=0: return 19
  if pwrite_fd(fd as uint,"!".ptr,1,0)!=-1: return 20
 0
'''

# Each query first reopens the original file and then receives a different file.
RANGE = r'''extern probes_ok() uint uses mem

main() int uses io mem:
 fd=open_fd("query.bin",5,0)
 if fd<0: return 1
 for op in [4 as int,5]:
  if sys_fs_lock_range(fd,op,7,1)!=0: return 2
  if sys_fs_lock_range(fd,op,7,1)!=-2: return 3
 if probes_ok()!=1: return 4
 if close_fd(fd as uint)!=0: return 5
 0
'''

REOPEN = r'''#include <windows.h>
#include <stdint.h>
static HANDLE probe;
static unsigned opened,locked,closed;
static HANDLE reopen(HANDLE file,DWORD access,DWORD share,DWORD flags) {
    if(probe) ExitProcess(21);
    probe=++opened%2 ? ReOpenFile(file,access,share,flags) :
        CreateFileW(L"other.bin",access,share,NULL,OPEN_EXISTING,flags,NULL);
    if(probe==INVALID_HANDLE_VALUE) ExitProcess(22);
    return probe;
}
static BOOL lock_probe(HANDLE file,DWORD flags,DWORD reserved,DWORD lo,DWORD hi,OVERLAPPED *p) {
    if(file!=probe || !(opened%2)) ExitProcess(23);
    locked++;
    return LockFileEx(file,flags,reserved,lo,hi,p);
}
static BOOL close_probe(HANDLE file) {
    if(file==probe) {
        probe=NULL;
        if(!CloseHandle(file)) ExitProcess(24);
        closed++;
        SetLastError(ERROR_NOT_SUPPORTED);
        return TRUE;
    }
    return CloseHandle(file);
}
uint64_t probes_ok(void) {
    return opened==4 && locked==2 && closed==4;
}
#define ReOpenFile reopen
#define LockFileEx lock_probe
#define CloseHandle close_probe
'''


def check(tmp, compilers, cc, runner, settings):
    cases = [("read", READ), ("write", WRITE)]
    if runner:
        (tmp / "query.bin").write_bytes(b"original")
        (tmp / "other.bin").write_bytes(b"different")
        (tmp / "reopen.h").write_text(REOPEN, encoding="ascii")
        cases.append(("range", RANGE))
    for mode, program in cases:
        include = ["-include", "reopen.h"] if mode == "range" else []
        source = tmp / f"{mode}.qq"
        source.write_text(program, encoding="ascii")
        for name, compiler in compilers:
            for profile, flags in (("dev", []), ("release", ["--release"])):
                label = f"{name}-{profile}-{mode}"
                generated = tmp / f"{label}.c"
                binary = generated.with_suffix(".exe" if runner else ".out")
                build([compiler, "build", *flags, "-t", "c11", "-o", generated, source], tmp, settings)
                build([cc, "-std=c11", "-Werror=implicit-function-declaration",
                       "-O2" if flags else "-O0", *include, generated, "-o", binary], tmp, settings)
                if mode == "range":
                    build([*runner, binary], tmp, settings)
                    print(f"PASS {label}", flush=True)
                    continue
                path = tmp / "position.bin"
                with path.open("wb") as file:
                    file.write(b"abcd")
                    file.seek(FAR)
                    file.write(b"hcd")
                build([*runner, binary], tmp, settings)
                with path.open("rb") as file:
                    head = file.read(4)
                    file.seek(FAR)
                    tail = file.read(4)
                want = b"hcd" if mode == "read" else b"hWX"
                if head != b"abcd" or tail != want or path.stat().st_size != FAR + 3:
                    raise AssertionError((label, head, tail, want, path.stat().st_size))
                if mode == "write" and (tmp / "created.bin").read_bytes() != b"ok":
                    raise AssertionError((label, "wrong file bytes after positioned write"))
                print(f"PASS {label}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--cc")
    parser.add_argument("--wine", type=Path)
    parser.add_argument("--linux-control", action="store_true")
    parser.add_argument("--allow-missing", action="store_true")
    args = parser.parse_args()
    wine = args.wine or Path(shutil.which("wine64") or "/usr/lib/wine/wine64")
    cc = shutil.which(args.cc or ("cc" if args.linux_control else "x86_64-w64-mingw32-gcc"))
    if sys.platform != "linux" or not cc or (not args.linux_control and not wine.is_file()):
        if args.allow_missing:
            print("skip C11 positioned I/O checks without Linux and the requested compiler and runner")
            return
        parser.error("C11 positioned I/O checks require Linux and the requested compiler and runner")
    compilers = (("stage0", args.stage0.resolve()), ("selfhost", args.selfhost.resolve()))
    settings = dict(os.environ, QQ_STD=str(args.std.resolve()), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-win-c11-positioned-") as directory:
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
