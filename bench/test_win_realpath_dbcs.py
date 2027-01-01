#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check exact Win64 real_path bytes and reopen CP932 filenames."""
from test_win_read_dir_dbcs import cp932_suite

SOURCE = r'''import std/fs
import std/io
import std/os
import std/str
extern SetCurrentDirectoryW(path const *u16) i32

probe(label,path str) int uses io alloc:
 use before = fs.read_all(path) !_: { io.println(f"{label} input failed"); return 1 }
 use resolved = fs.real_path(path) !_: { io.println(f"{label} resolution failed"); return 2 }
 io.println(f"{label} {resolved.as_str()}")
 use after = fs.read_all(resolved.as_str()) !_: { io.println(f"{label} reopen failed"); return 3 }
 if before.as_str() != label || after.as_str() != label: return 4
 0

// The resolved parent contains U+00E9, which has no exact CP932 spelling.
lossy_parent() int uses io alloc mem:
 name = ['p' as u16, '-', 0x00e9, 0]
 if SetCurrentDirectoryW(&name[0]) == 0: return 12
 use leaf = fs.read_all("leaf.txt") !_: return 13
 if leaf.as_str() != "original": return 14
 use wrong = fs.real_path("leaf.txt") !_: return 0
 15

// The DOS spelling of a distinct extended name can open the unsuffixed sibling.
check_name(path str) int uses io alloc:
 use sibling = fs.read_all("plain/file.txt") !_: return 17
 if sibling.as_str() != "ascii": return 18
 use resolved = fs.real_path(path) !_: return 0
 use after = fs.read_all(resolved.as_str()) !_: return 19
 if after.as_str() != "distinct": return 20
 0

main() int uses io alloc mem:
 result = probe("ascii", "plain\\file.txt")
 result += probe("trail", "mix\\solo\x83\x5c.dat")
 result += probe("pair", "mix\\pair\x83\x83\\leaf.txt")
 use cwd = os.cwd() !_: return 10
 use ext = str.buf_from("\\\\?\\")
 for c in cwd.as_str(): ext.push_byte(if c == '/': '\\' else: c)
 for suffix in [".", " "]:
  use file = f"{ext.as_str()}\\plain\\file.txt{suffix}"
  fs.write_all(file.as_str(), "distinct") !_: return 16
  status = check_name(file.as_str())
  fs.remove(file.as_str()) !_: return 21
  if status != 0: return status
 ext.push("\\mix\\after\x95\x5c\\then\x83\x83\\leaf.txt")
 result += probe("extended", ext.as_str())
 if result != 0: return result
 use missing = fs.real_path("known-missing.txt") !_: return lossy_parent()
 11
'''
FILES = {
    "ascii": b"plain/file.txt",
    "trail": b"mix/solo\x83\x5c.dat",
    "pair": b"mix/pair\x83\x83/leaf.txt",
    "extended": b"mix/after\x95\x5c/then\x83\x83/leaf.txt",
}


def prepare(case_dir, base):
    for label, raw in FILES.items():
        path = case_dir / raw.decode("cp932")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(label.encode("ascii"))
    # Best-fit CP932 would redirect the resolved path to a different file.
    for parent, contents in (("p-é", b"original"), ("p-e", b"different")):
        (case_dir / parent).mkdir()
        (case_dir / parent / "leaf.txt").write_bytes(contents)
    return [label.encode("ascii") + b" " + base.encode("cp932") + b"/" + raw for label, raw in FILES.items()]


if __name__ == "__main__":
    cp932_suite(__doc__, "realpath", SOURCE, prepare)
