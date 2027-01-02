#!/usr/bin/env python3
"""Check WASI Preview 1 packed directory listings across host record boundaries."""

import argparse
import os
from pathlib import Path
import shutil
import tempfile

from test_wasi_rename import node_execute
from wasm_test_support import ROOT, build_wasi, execute_wasi, imports, require, run


LIST = r'''
import std/fs
import std/io

_missing(path str) bool uses io alloc:
 _=fs.list_dir(path) !io: return true
 false

main() int uses io alloc:
 if !_missing("missing")||!_missing("data/file-雪")||!_missing("")||!_missing("data\0extra"): return 11
 if raw=sys_read_dir("data",3): return 12
 walked=fs.walk_dir("C:") !io: return 31
 if walked.len()!=2||walked.name(0)!="C:/sub"||walked.kind(0)!=fs.PK_DIR: return 32
 if walked.relative(1)!="sub/back\\slash"||walked.kind(1)!=fs.PK_FILE: return 33
 first=fs.list_dir("data-link") !io: return 13
 first.sort_names()
 for i..24:
  d=fs.list_dir("empty") !io: return 14
  if d.len()!=0: return 15
 if first.len()!=73||first.name(0)!="..a": return 16
 for name,kind in first.iter():
  io.write_stdout(f"{kind} {name}\0") !write: return 17
 0
'''

NO_PREOPEN = '''
main() int uses io alloc:
 if raw=sys_read_dir("."): return 18
 0
'''


MODEL = """
import std/fs

_one(path str,n uint,kind int) bool uses io alloc:
 d=fs.list_dir(path) !io: return false
 d.len()==1&&d.name(0).len==n&&d.kind(0)==kind

_missing(path str) bool uses io alloc:
 _=fs.list_dir(path) !io: return true
 false

main() int uses io alloc:
 for i..96:
  if !_one("reuse",1,1)||!_missing("close-error"): return 21
 mixed=fs.list_dir("mixed") !io: return 22
 if mixed.len()!=3||mixed.name(0).len!=5000||mixed.name(1).len!=3200: return 23
 if mixed.kind(0)!=1||mixed.kind(1)!=2||mixed.name(2)!="s"||mixed.kind(2)!=3: return 24
 if mixed.name(0)[4999]!='a'||mixed.name(1)[3199]!='b': return 25
 header=fs.list_dir("header") !io: return 26
 if header.len()!=2||header.name(0).len!=4065||header.name(1)!="next": return 27
 if !_one("exact",4072,0)||!_one("byte-bound",16_777_214,1): return 28
 bound=fs.list_dir("entry-bound") !io: return 29
 if bound.len()!=1_000_000||bound.name(999_999)!="00f423f": return 30
 for path in ["short", "over-report", "read-error", "unchanged", "empty-name", "byte-over", "entry-over"]:
  if !_missing(path): return 31
 0
"""


def directory(root):
    data = root / "data"
    data.mkdir()
    (root / "empty").mkdir()
    # The guest treats the colon and backslash as ordinary filename bytes.
    child = root / "C:" / "sub"
    child.mkdir(parents=True)
    (child / r"back\slash").touch()
    (root / "data-link").symlink_to("data")
    names = {"..a": 1, ".dot": 1, "file-雪": 1, "a\nname": 1, "雪" * 85: 1}
    names.update({f"entry-{i:03}-" + "雪" * 32: 1 for i in range(64)})
    for name in names:
        (data / name).touch()
    (data / "sub").mkdir()
    (data / "link").symlink_to("sub")
    (data / "dangling").symlink_to("missing")
    os.mkfifo(data / "pipe")
    names.update({"sub": 2, "link": 3, "dangling": 3, "pipe": 0})
    return b"".join(f"{names[name]} {name}\0".encode() for name in sorted(names))


def check(qq, root, release, wasmtime, node):
    want = directory(root)
    listing, _ = build_wasi(qq, root, "listing", LIST, release)
    absent, _ = build_wasi(qq, root, "no_preopen", NO_PREOPEN, release)
    need = {"path_open", "fd_readdir", "fd_close", "fd_write", "proc_exit"}
    require(imports(listing.read_bytes()) == need | {"fd_fdstat_get", "path_filestat_get"}, listing.name)
    require(imports(absent.read_bytes()) == need, absent.name)
    if wasmtime:
        execute_wasi(wasmtime, listing, stdout=want, directory=root)
        execute_wasi(wasmtime, absent, stdout=b"")
        print(f"WASI {root.name} listing passed on Wasmtime", flush=True)
    if node:
        node_execute(node, listing, root, stdout=want)
        node_execute(node, absent)
        print(f"WASI {root.name} listing passed on Node", flush=True)
        model, _ = build_wasi(qq, root, "model", MODEL, release)
        require(imports(model.read_bytes()) == need, model.name)
        model_host = ROOT / "bench/wasm_wasi_readdir.cjs"
        result = run([node, str(model_host), str(model)])
        require((result.returncode, result.stdout, result.stderr) == (0, b"", b""), result)
        print(f"WASI {root.name} modeled records, limits and cleanup passed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--wasmtime", default=shutil.which("wasmtime"))
    parser.add_argument("--node", default=shutil.which("node"))
    args = parser.parse_args()
    if not args.wasmtime and not args.node:
        parser.error("Wasmtime or Node is required")
    with tempfile.TemporaryDirectory(prefix="qq_wasi_readdir_") as directory:
        workspace = Path(directory).resolve()
        for release in (False, True):
            root = workspace / ("release" if release else "dev")
            root.mkdir()
            check(args.qq.resolve(), root, release, args.wasmtime, args.node)


if __name__ == "__main__":
    main()
