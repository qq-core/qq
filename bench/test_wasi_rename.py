#!/usr/bin/env python3
"""Exercise WASI Preview 1 rename through a preopened directory."""

import argparse
from functools import partial
from pathlib import Path
import shutil
import tempfile

from wasm_wasi import ROOT, build, execute, imports, require, run


RENAME = '''
import std/fs

main() int uses io:
 if sys_rename("upload", "report-雪") != 0: return 11
 if sys_rename("absent", "report-雪") != -1: return 12
 if sys_rename("report-雪", "absent-dir/new") != -1: return 13
 if sys_rename("report-雪", "report-雪") != 0: return 14
 fs.rename("queues/spool", "archived-work") !_ { return 15 }
 fs.rename("report-link", "archived-link") !_ { return 16 }
 fd = open_fd("report-雪", 0, 0)
 if fd < 0: return 17
 if close_fd(fd) != 0: return 18
 0
'''

NO_PREOPEN = '''
main() int uses io: if sys_rename("upload", "report-雪") == -1: 0 else: 19
'''

NODE = """
const { readFileSync } = require('node:fs')
const { WASI } = require('node:wasi')
const [image, dir] = process.argv.slice(1)
const preopens = dir ? { '/': dir } : {}
const wasi = new WASI({ version: 'preview1', preopens, returnOnExit: true })
const mod = new WebAssembly.Module(readFileSync(image))
const inst = new WebAssembly.Instance(mod, { wasi_snapshot_preview1: wasi.wasiImport })
process.exitCode = wasi.start(inst)
"""


def node_execute(node, image, directory=None, *, stdout=b""):
    result = run([node, "--no-warnings", "-e", NODE, str(image), str(directory or "")])
    require((result.returncode, result.stdout, result.stderr) == (0, stdout, b""), (image.name, result))


def prepare(directory):
    (directory / "queues" / "spool").mkdir(parents=True)
    (directory / "queues" / "spool" / "child").write_bytes(b"child bytes")
    (directory / "upload").write_bytes(b"replacement bytes")
    (directory / "report-雪").write_bytes(b"original bytes")
    (directory / "report-link").symlink_to("report-雪")


def check(qq, root, release, wasmtime, node):
    rename, _ = build(qq, root, "rename", RENAME, release)
    no_preopen, _ = build(qq, root, "rename_no_preopen", NO_PREOPEN, release)
    require(imports(rename.read_bytes()) - {"fd_write"} == {"proc_exit", "path_rename", "path_open", "fd_close"}, root)
    require(imports(no_preopen.read_bytes()) == {"proc_exit", "path_rename"}, root)
    runners = []
    if wasmtime:
        runners.append(("Wasmtime", partial(execute, wasmtime, stdout=b"")))
    if node:
        runners.append(("Node", partial(node_execute, node)))
    for name, run_guest in runners:
        directory = root / name
        prepare(directory)
        run_guest(no_preopen)
        run_guest(rename, directory=directory)
        entries = sorted(p.name for p in directory.iterdir())
        require(entries == ["archived-link", "archived-work", "queues", "report-雪"], (directory, entries))
        require(not list((directory / "queues").iterdir()), directory)
        require((directory / "report-雪").read_bytes() == b"replacement bytes", directory)
        require((directory / "archived-work" / "child").read_bytes() == b"child bytes", directory)
        require((directory / "archived-link").readlink() == Path("report-雪"), directory)
        print(f"WASI {root.name} rename passed on {name}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--wasmtime", default=shutil.which("wasmtime"))
    parser.add_argument("--node", default=shutil.which("node"))
    args = parser.parse_args()
    if not args.wasmtime and not args.node:
        parser.error("Wasmtime or Node is required")
    with tempfile.TemporaryDirectory(prefix="qq_wasi_rename_") as directory:
        for release in (False, True):
            root = Path(directory) / ("release" if release else "dev")
            root.mkdir()
            check(args.qq.resolve(), root, release, args.wasmtime, args.node)


if __name__ == "__main__":
    main()
