#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check exact Win64 real_path bytes and reopen CP932 filenames."""
from test_win_read_dir_dbcs import cp932_suite

SOURCE = r'''import std/fs
import std/io
import std/os
import std/str

probe(label,path str) int uses io alloc:
 use before = fs.read_all(path) !_: { io.println(f"{label} input failed"); return 1 }
 use resolved = fs.real_path(path) !_: { io.println(f"{label} resolution failed"); return 2 }
 io.println(f"{label} {resolved.as_str()}")
 use after = fs.read_all(resolved.as_str()) !_: { io.println(f"{label} reopen failed"); return 3 }
 if before.as_str() != label || after.as_str() != label: return 4
 0

main() int uses io alloc:
 result = probe("ascii", "plain\\file.txt")
 result += probe("trail", "mix\\solo\x83\x5c.dat")
 result += probe("pair", "mix\\pair\x83\x83\\leaf.txt")
 use cwd = os.cwd() !_: return 10
 use ext = str.buf_from("\\\\?\\")
 for c in cwd.as_str(): ext.push_byte(if c == '/': '\\' else: c)
 ext.push("\\mix\\after\x95\x5c\\then\x83\x83\\leaf.txt")
 result += probe("extended", ext.as_str())
 use missing = fs.real_path("known-missing.txt") !_: return result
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
    return [label.encode("ascii") + b" " + base.encode("cp932") + b"/" + raw for label, raw in FILES.items()]


if __name__ == "__main__":
    cp932_suite(__doc__, "realpath", SOURCE, prepare)
