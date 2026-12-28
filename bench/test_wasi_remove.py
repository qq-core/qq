#!/usr/bin/env python3
"""Exercise WASI file and empty-directory removal through a preopen."""

import argparse
from functools import partial
from pathlib import Path
import shutil
import tempfile

from test_wasi_rename import node_execute
from wasm_wasi import ROOT, build, execute, imports


REMOVE = '''
import std/fs

main() int uses io:
 fs.remove("cache/chunk-雪") !_ { return 11 }
 if remove_file("cache/absent") == 0: return 12
 if remove_file("empty") == 0: return 13
 fs.remove("file-link") !_ { return 14 }
 fs.remove("dangling") !_ { return 15 }
 if sys_rmdir("nonempty") == 0: return 16
 if sys_rmdir("keep") == 0: return 17
 if sys_rmdir("dir-link") == 0: return 18
 if sys_rmdir("missing") == 0: return 19
 fs.remove_dir("empty") !_ { return 20 }
 0
'''


def prepare(directory):
    (directory / "cache").mkdir(parents=True)
    (directory / "cache" / "chunk-雪").write_bytes(b"temporary bytes")
    (directory / "empty").mkdir()
    (directory / "nonempty").mkdir()
    (directory / "nonempty" / "child").write_bytes(b"child bytes")
    (directory / "keep").write_bytes(b"keep bytes")
    (directory / "file-link").symlink_to("keep")
    (directory / "dir-link").symlink_to("empty", target_is_directory=True)
    (directory / "dangling").symlink_to("absent")


def check_files(directory):
    names = sorted(path.name for path in directory.iterdir())
    if names != ["cache", "dir-link", "keep", "nonempty"] or any((directory / "cache").iterdir()):
        raise AssertionError(f"unexpected entries after removal in {directory}: {names}")
    if (directory / "keep").read_bytes() != b"keep bytes":
        raise AssertionError("removal changed the file symlink target")
    if (directory / "nonempty" / "child").read_bytes() != b"child bytes":
        raise AssertionError("removal changed the nonempty directory")
    if (directory / "dir-link").readlink() != Path("empty"):
        raise AssertionError("removal changed the directory symlink")


def check(qq, root, release, wasmtime, node):
    remove, _ = build(qq, root, "remove", REMOVE, release)
    preopen = []
    for name, op, interface in (("file", "remove_file", "path_unlink_file"),
                                ("dir", "sys_rmdir", "path_remove_directory")):
        source = f'main() int uses io: if {op}("missing") == -1: 0 else: 21\n'
        image, _ = build(qq, root, f"no_preopen_{name}", source, release)
        linked = imports(image.read_bytes())
        if linked != {"proc_exit", interface}:
            raise AssertionError(f"unexpected imports in {image.name}: {sorted(linked)}")
        preopen.append(image)
    runners = []
    if wasmtime:
        runners.append(("Wasmtime", partial(execute, wasmtime, stdout=b"")))
    if node:
        runners.append(("Node", partial(node_execute, node)))
    for name, run_guest in runners:
        for image in preopen:
            run_guest(image)
        directory = root / name
        prepare(directory)
        run_guest(remove, directory=directory)
        check_files(directory)
        print(f"WASI {root.name} file and directory removal passed on {name}", flush=True)


def main():
    if not __debug__:
        raise SystemExit("WASI build and runner checks require Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--wasmtime", default=shutil.which("wasmtime"))
    parser.add_argument("--node", default=shutil.which("node"))
    args = parser.parse_args()
    if not args.wasmtime and not args.node:
        parser.error("Wasmtime or Node is required")
    with tempfile.TemporaryDirectory(prefix="qq_wasi_remove_") as directory:
        workspace = Path(directory).resolve()
        for release in (False, True):
            root = workspace / ("release" if release else "dev")
            root.mkdir()
            check(args.qq.resolve(), root, release, args.wasmtime, args.node)


if __name__ == "__main__":
    main()
