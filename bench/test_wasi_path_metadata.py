#!/usr/bin/env python3
"""Check WASI Preview 1 path lookups and metadata imports."""

import argparse
from functools import partial
import os
from pathlib import Path
import shutil
import tempfile

from test_wasi_rename import node_execute
from wasm_wasi import ROOT, build, execute, imports, require


PATHS = r'''
import std/fs
main() int uses io:
 if !(fs.exists("file-雪")&&fs.path_kind("file-雪")==fs.PK_FILE): return 11
 if !(fs.exists("dir")&&fs.path_kind("dir")==fs.PK_DIR): return 12
 if !(fs.exists("file-link")&&fs.path_kind("file-link")==fs.PK_LINK): return 13
 if !(fs.exists("dir-link")&&fs.path_kind("dir-link")==fs.PK_LINK): return 14
 if !(fs.exists("dir-link/child")&&fs.path_kind("dir-link/child")==fs.PK_FILE): return 15
 if !(!fs.exists("dangling")&&fs.path_kind("dangling")==fs.PK_LINK): return 16
 if !(!fs.exists("missing")&&fs.path_kind("missing")==fs.PK_MISSING): return 17
 if !(fs.exists("fifo")&&fs.path_kind("fifo")==fs.PK_OTHER): return 18
 if !(!fs.exists("file-雪\0extra")&&fs.path_kind("file-雪\0extra")==fs.PK_MISSING): return 19
 detail=fs.stat("file-link") !_ { return 8 }
 if !(detail.size==7&&detail.mode==0o100000): return 20
 0
'''

def check(qq, root, release, wasmtime, node):
    paths = root / "paths"
    (paths / "dir").mkdir(parents=True)
    (paths / "file-雪").write_bytes(b"payload")
    (paths / "dir" / "child").touch()
    for link, target in (("file-link", "file-雪"), ("dir-link", "dir"), ("dangling", "missing")):
        (paths / link).symlink_to(target)
    os.mkfifo(paths / "fifo")

    expected = {"proc_exit", "path_filestat_get"}
    images = []
    for stem, failure in (("exists", 'file_exists("file-雪")'), ("kind", 'sys_path_kind("file-雪") != -1')):
        image, _ = build(qq, root, stem, f"main() int uses io: if {failure}: 7 else: 0\n", release)
        require(imports(image.read_bytes()) == expected, image.name)
        images.append((image, None))
    image, _ = build(qq, root, "path_queries", PATHS, release)
    require(imports(image.read_bytes()) - {"fd_write"} == expected, image.name)
    images.append((image, paths))
    runners = []
    if wasmtime:
        runners.append(("Wasmtime", partial(execute, wasmtime, stdout=b"")))
    if node:
        runners.append(("Node", partial(node_execute, node)))
    for name, run_guest in runners:
        for image, directory in images:
            run_guest(image, directory=directory)
        print(f"WASI {root.name} path metadata passed on {name}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--wasmtime", default=shutil.which("wasmtime"))
    parser.add_argument("--node", default=shutil.which("node"))
    args = parser.parse_args()
    if not args.wasmtime and not args.node:
        parser.error("Wasmtime or Node is required")
    with tempfile.TemporaryDirectory(prefix="qq_wasi_paths_") as directory:
        workspace = Path(directory).resolve()
        for release in (False, True):
            root = workspace / ("release" if release else "dev")
            root.mkdir()
            check(args.qq.resolve(), root, release, args.wasmtime, args.node)


if __name__ == "__main__":
    main()
