#!/usr/bin/env python3
"""Check listing limits and partial reads without creating a million files."""
from __future__ import annotations

import argparse
import os
import platform
import tempfile
from pathlib import Path

from test_sys_stdlib import run

ROOT = Path(__file__).resolve().parent.parent
PROBE = '''import std/fs
import std/str
root_at(n uint) str.Buf uses alloc:
 root=str.repeat("/",n)
 root[0]='.'
 root[n-1]='.'
 root
wide_joined_entry() int uses alloc io:
 cap=16_777_216
 root=root_at(cap-4)
 listing=fs.walk_dir(root.as_str()) !io: return 12
 if listing.len()!=1||listing.kind(0)!=fs.PK_FILE||listing.relative(0)!="x": return 13
 name=listing.name(0)
 if name.len!=cap-2||!str.starts_with(name,root.as_str())||name[root.len..]!="/x": return 14
 over=root_at(cap-3)
 _=fs.walk_dir(over.as_str()) !io: return 0
 15
listing() int uses io alloc:
 d=fs.list_dir(".") !io: return -1
 d.len() as int
exact_listing() int uses io alloc:
 d=fs.list_dir(".") !io: return 4
 if d.len()!=65_536: return 4
 // The final name starts 255 bytes from the end of the 16 MiB buffer.
 marker=str.repeat("!",254)
 if d.name(65_535)!=marker.as_str()||d.kind(65_535)!=fs.PK_LINK: return 16
 d.sort_names()
 if d.name(0)!=marker.as_str()||d.kind(0)!=fs.PK_LINK: return 17
 0
main() int uses io alloc:
 if listing()!=0: return 1
 if listing()!=1_000_000: return 2
 if listing()!=-1: return 3
 code=exact_listing()
 if code!=0: return code
 if listing()!=-1: return 5
 if listing()!=-1: return 6
 if listing()!=-1: return 7
 if listing()!=1: return 8
 // Two listings fit separately. Their joined paths consume exactly 16 MiB, then one byte more.
 d=fs.walk_dir(".") !io: return 9
 // The shortest child sorts first after being pushed at the highest name offset.
 if d.len()!=65537||d.name(1).len!=249||d.kind(1)!=fs.PK_FILE: return 10
 rejected=false
 _=fs.walk_dir(".") !io { rejected=true; fs.DirList{} }
 if !rejected: return 11
 // A single joined name occupies the remaining bytes after its kind and terminator.
 wide_joined_entry()
'''
# Use real open and close calls. A successful read can leave errno nonzero.
DIRENTS = '''#include <dirent.h>
#include <errno.h>
#include <string.h>
static unsigned scenario, i;
static struct dirent e;
struct dirent *__wrap_readdir(DIR *dir) {
 (void)dir;
 const unsigned counts[] = {0,1000000,1000001,65536,65536,2,1,1,1,65536,1,65536,1,1};
 unsigned j=i++;
 if (j>=2 && j-2>=counts[scenario]) {
  if (scenario==5) errno=EIO;
  return NULL;
 }
 unsigned n=j<2 ? j+1 : (scenario==3 || scenario==4) ? 254 : 1;
 if (scenario==4 && j==2) ++n;
 // "./x" costs 5 bytes. Each "./x/<250 bytes>" costs 256 including kind and NUL.
 if (j>=2 && (scenario==9 || scenario==11)) n=j==2 ? (scenario==9 ? 245 : 246) : 250;
 int marker=scenario==3 && j==65537;
 memset(e.d_name,j<2 ? '.' : marker ? '!' : 'x',n);
 e.d_name[n]=0;
 e.d_type=marker ? DT_LNK : (scenario==8 || scenario==10) ? DT_DIR : DT_REG;
 errno=EAGAIN;
 return &e;
}
int __real_closedir(DIR *);
int __wrap_closedir(DIR *dir) {
 i=0;
 int rc=__real_closedir(dir);
 return scenario++==6 ? -1 : rc;
}
'''


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    ap.add_argument("--cc", default="cc")
    args = ap.parse_args()
    if platform.system() != "Linux":
        print("SKIP readdir interposition needs GNU ld or LLD on Linux")
        return
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq-dir-") as directory:
        temp = Path(directory)
        (temp / "x").mkdir()
        (temp / "probe.qq").write_text(PROBE)
        (temp / "dirents.c").write_text(DIRENTS)
        run([args.qq.resolve(), "build", "--release", "-t", "c11", "-o", "probe.c", "probe.qq"], temp, settings)
        run([args.cc, "-O1", "probe.c", "dirents.c", "-Wl,--wrap=readdir,--wrap=closedir", "-o", "probe"], temp, settings)
        run([temp / "probe"], temp, settings)
    print("PASS listing and joined walk limits, partial reads and close errors")


if __name__ == "__main__":
    main()
