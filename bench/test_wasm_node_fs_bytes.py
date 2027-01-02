#!/usr/bin/env python3
"""Verify the Wasm image and exercise Linux file modes and filename bytes through its Node launcher."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from verify_receipts import build_probe
from verify_wasm_node import build_launcher, node_command, verify_image


ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = b"file payload"
SOURCE = r"""import std/fs
import std/str

probe(dir, want, moved str) int uses io alloc:
 ls=fs.list_dir(dir) !io: return 1
 if ls.len()!=1||ls.kind(0)!=fs.PK_FILE: return 2
 name=ls.name(0)
 if name!=want: return 3
 p=f"{dir}/{name}"
 out=str.buf_with_cap(32)
 fs.read_into(p.as_str(),&out) !open { return 4 } !read { return 5 }
 if out.as_str()!="file payload"||!fs.exists(p.as_str())||fs.path_kind(p.as_str())!=fs.PK_FILE: return 6
 info=fs.stat(p.as_str()) !io: return 7
 if info.size!=out.len: return 8
 real=fs.real_path(p.as_str()) !io: return 9
 suffix=f"/{p.as_str()}"
 if !str.ends_with(real.as_str(),suffix.as_str()): return 10
 dst=f"{dir}/{moved}"
 fs.rename(p.as_str(),dst.as_str()) !io: return 11
 if fs.exists(p.as_str())||!fs.exists(dst.as_str()): return 12
 after=fs.list_dir(dir) !io: return 13
 if after.len()!=1||after.name(0)!=moved: return 14
 fs.remove(dst.as_str()) !io: return 15
 0

main() int uses io alloc:
 mode=arg(1)
 if mode=="create":
  for i,permissions in [0,1<<32,(1<<32)|0o600]:
   path=f"mode-{i}"
   fd=open_fd(path.as_str(),4,permissions)
   if fd<0||close_fd(fd)!=0: return 17
  return 0
 if mode=="ascii": return probe("ascii","name","moved")
 if mode=="utf8": return probe("utf8-\xc3\xa9","\xef\xbb\xbfname","moved-\xe2\x82\xac")
 if mode=="raw_file": return probe("raw-file","name-\xff","moved-\xfe")
 if mode=="raw_dir": return probe("raw-dir-\xff","name-\xfe","moved-\x80")
 16
"""
CASES = (
    ("ascii", b"ascii", b"name"),
    ("utf8", b"utf8-\xc3\xa9", b"\xef\xbb\xbfname"),
    ("raw_file", b"raw-file", b"name-\xff"),
    ("raw_dir", b"raw-dir-\xff", b"name-\xfe"),
)


def run_roundtrips(launcher, checked, root, settings, profile):
    command = node_command(launcher, checked, root, settings)
    failures = []
    for case, directory, name in CASES:
        raw = os.path.join(os.fsencode(root), directory)
        os.mkdir(raw)
        with open(os.path.join(raw, name), "wb") as stream:
            stream.write(PAYLOAD)
        proc = subprocess.run(
            [*command, case], cwd=root, env=settings, capture_output=True, timeout=30,
        )
        remaining = os.listdir(raw)
        if proc.returncode or proc.stdout or proc.stderr or remaining:
            failures.append((profile, case, proc.returncode, proc.stdout, proc.stderr, remaining))
        else:
            print(f"PASS {profile} verified Node Wasm filename round trip for {case}")
    proc = subprocess.run([*command, "create"], cwd=root, env=settings, capture_output=True, timeout=30, umask=0o022)
    if proc.returncode or proc.stdout or proc.stderr:
        failures.append((profile, "create", proc.returncode, proc.stdout, proc.stderr))
    else:
        modes = tuple((root / f"mode-{i}").stat().st_mode & 0o777 for i in range(3))
        if modes != (0o644, 0, 0o600):
            failures.append((profile, "create", tuple(map(oct, modes))))
    return failures


PLATFORM = r'''
mut order uint

mark(value uint) uint uses state:
 order=order*10+value
 value

name(step uint,s str) str uses state:
 _=mark(step)
 s

query(fd int,op uint,a,b str) int uses io state:
 order=0
 result=sys_fs_at(fd+(mark(1) as int)-1,op+mark(2)-2,name(3,a),name(4,b))
 if order==1234: result else: -4

main() int uses io state:
 abi=sys_fs_at(-1,0x100,"","")
 if abi!=0&&abi!=0x30000: return 31
 if query(-1,0x100,"","")!=abi: return 32
 if query(-1,0x100,"x","")!=-2||query(-1,0x100,"","y")!=-2: return 33
 if query(0xffffffff,0x100,"","")!=-2||query(-1,0x100000100,"","")!=-2: return 34
 if query(-1,0,"","")!=-2||sys_fs_at(-1,0,"","")!=-2: return 35
 if abi==0x30000: 3 else: 0
'''


def check_platform(launcher, checked, root, settings):
    command = node_command(launcher, checked, root, settings)
    # Model the Windows branch without relying on a Windows filesystem.
    preload = root / "platform.cjs"
    preload.write_text("Object.defineProperty(process, 'platform', {value: 'win32'})")
    for extra, expected in (([], 0), (["--require", preload], 3)):
        proc = subprocess.run([command[0], *extra, *command[1:]], cwd=root, env=settings,
                              capture_output=True, timeout=30)
        if proc.returncode != expected or proc.stdout or proc.stderr:
            raise ValueError((root.name, "platform", expected, proc))
    print(f"PASS {root.name} verified Node path platform query")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = ap.parse_args()
    if sys.platform != "linux":
        print("SKIP Linux filename bytes require a Linux filesystem")
        return

    qq = args.qq.resolve()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        source = folder / "roundtrip.qq"
        source.write_text(SOURCE, encoding="utf-8")
        probe = build_probe(qq, ROOT, folder, settings)
        launcher = build_launcher(qq, folder, settings)
        platform = folder / "platform.qq"
        platform.write_text(PLATFORM)
        mkdir_source = ROOT / "tests/qq/fs_mkdir_all_paths.qq"
        for profile, release in (("dev", False), ("release", True)):
            root = folder / profile
            root.mkdir()
            checked = verify_image(qq, probe, source, root, settings, release)
            failures.extend(run_roundtrips(launcher, checked, root, settings, profile))
            checked = verify_image(qq, probe, platform, root, settings, release)
            check_platform(launcher, checked, root, settings)
            checked = verify_image(qq, probe, mkdir_source, root, settings, release)
            command = node_command(launcher, checked, root, settings)
            proc = subprocess.run(command, cwd=root, env=settings, capture_output=True, timeout=30)
            if proc.returncode or proc.stdout or proc.stderr:
                failures.append((profile, "mkdir", proc.returncode, proc.stdout, proc.stderr))
            else:
                print(f"PASS {profile} verified Node Wasm directory creation")
    if failures:
        raise ValueError(failures)


if __name__ == "__main__":
    main()
