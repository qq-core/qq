#!/usr/bin/env python3
"""Check WASI directory creation through a preopened directory."""

import argparse
from functools import partial
from pathlib import Path
import shutil
import tempfile

from test_wasi_rename import node_execute
from wasm_test_support import ROOT, build_wasi, execute_wasi, imports


RAW = '''
main() int uses io:
 if mkdir("base/raw-雪") != 0: return 11
 if mkdir("base/raw-雪") != -1: return 12
 if mkdir("absent/child") != -1: return 13
 if mkdir("keep") != -1: return 14
 0
'''

NO_PREOPEN = '''
main() int uses io: if mkdir("unavailable") == -1: 0 else: 15
'''

PUBLIC = '''
import std/fs

_denies_make(path str) bool uses io:
 fs.make_dir(path) !io: return true
 false

_denies_all(path str) bool uses io:
 fs.mkdir_all(path) !io: return true
 false

main() int uses io:
 if !_denies_make("absent/child"): return 21
 fs.make_dir("base/new-雪///") !io: return 22
 if !_denies_make("base/new-雪") || !_denies_make("keep"): return 23
 fs.mkdir_all("base/deep/branch/leaf/") !io: return 24
 fs.mkdir_all("base/deep/branch/leaf") !io: return 25
 if !_denies_all("keep/child"): return 26
 if !_denies_make("alias/child"): return 27
 0
'''


def build_mkdir(qq, root, release, stem, source, path_query=False):
    image, _ = build_wasi(qq, root, stem, source, release)
    expected = {"proc_exit", "path_create_directory"}
    names = imports(image.read_bytes())
    if path_query:
        expected.add("path_filestat_get")
        # The SDK retains a native close branch and may emit trap reporting.
        names.difference_update({"fd_close", "fd_write"})
    if names != expected:
        raise ValueError(f"Imports for {stem} are {sorted(names)}, expected {sorted(expected)}")
    return image


def check_tree(directory):
    expected = {"base", "base/raw-雪", "base/new-雪", "base/deep", "base/deep/branch", "base/deep/branch/leaf"}
    entries = {p.relative_to(directory).as_posix() for p in directory.rglob("*")}
    if entries != expected | {"alias", "keep"} or any(not (directory / p).is_dir() for p in expected):
        raise ValueError(f"Unexpected directory entries {sorted(entries)}")
    if (directory / "alias").readlink() != Path("base") or (directory / "keep").read_bytes() != b"existing file":
        raise ValueError("An existing directory entry changed")


def prepare(directory):
    (directory / "base").mkdir(parents=True)
    (directory / "alias").symlink_to("base", target_is_directory=True)
    (directory / "keep").write_bytes(b"existing file")


def check(qq, root, release, runners):
    raw = build_mkdir(qq, root, release, "raw_mkdir", RAW)
    denied = build_mkdir(qq, root, release, "no_preopen", NO_PREOPEN)
    public = build_mkdir(qq, root, release, "public_mkdir", PUBLIC, path_query=True)
    for runner, run_guest in runners:
        run_guest(denied)
        directory = root / runner
        prepare(directory)
        run_guest(raw, directory=directory)
        run_guest(public, directory=directory)
        check_tree(directory)
        print(f"WASI {root.name} directory creation passed on {runner}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--wasmtime", default=shutil.which("wasmtime"))
    parser.add_argument("--node", default=shutil.which("node"))
    args = parser.parse_args()
    runners = []
    if args.wasmtime:
        runners.append(("Wasmtime", partial(execute_wasi, args.wasmtime, stdout=b"")))
    if args.node:
        runners.append(("Node", partial(node_execute, args.node)))
    if not runners:
        parser.error("Wasmtime or Node is required")
    with tempfile.TemporaryDirectory(prefix="qq_wasi_mkdir_") as directory:
        for release in (False, True):
            root = Path(directory).resolve() / ("release" if release else "dev")
            root.mkdir()
            check(args.qq.resolve(), root, release, runners)


if __name__ == "__main__":
    main()
