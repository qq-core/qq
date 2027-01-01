#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check byte-range lock argument order and unsupported targets."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from test_fs_range_lock import interpreter_locks

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """
_step(p *uint,digit,value uint) uint:
 *p=*p * 10+digit
 value

main() int uses io:
 trace=0
 r=sys_fs_lock_range(_step(&trace,1,7) as int,_step(&trace,2,4) as int,
  _step(&trace,3,0x7fff_ffff_ffff_fffe),_step(&trace,4,1))
 if trace!=1234||r!={expected}: return 10
"""
WASM_VALIDATION = """\
 trace=0
 r=sys_fs_lock_range(_step(&trace,1,0x1_0000_0007) as int,_step(&trace,2,5) as int,
  _step(&trace,3,17),_step(&trace,4,1))
 if trace!=1234||r!=-2: return 11
 for op in [-0x1_0000_0000,-1,0,6,0x1_0000_0001]:
  if sys_fs_lock_range(7,op,0,1)!=-2: return 12
 if sys_fs_lock_range(7,2,0,0)!=-2: return 13
 if sys_fs_lock_range(7,2,0,0x8000_0000_0000_0000)!=-2: return 14
 if sys_fs_lock_range(7,5,0x7fff_ffff_ffff_ffff,1)!=-2: return 15
 if sys_fs_lock_range(7,4,1,0x7fff_ffff_ffff_ffff)!=-2: return 16
 if sys_fs_lock_range(7,1,0,0x7fff_ffff_ffff_ffff)!=-3: return 17
 if sys_fs_lock_range(-1,2,0,1)!=-2: return 18
 7
"""
RUNNER = """
const fs = require("node:fs")
const [target, path] = process.argv.slice(2)
const moduleBytes = new WebAssembly.Module(fs.readFileSync(path))
if (target === "wasm32") {
  process.exitCode = Number(new WebAssembly.Instance(moduleBytes, {}).exports.main())
} else {
  const { WASI } = require("node:wasi")
  const wasi = new WASI({ version: "preview1", returnOnExit: true })
  const instance = new WebAssembly.Instance(moduleBytes, { wasi_snapshot_preview1: wasi.wasiImport })
  process.exitCode = wasi.start(instance)
}
"""


def expect_fallback(command, label, settings):
    result = subprocess.run(command, env=settings, capture_output=True, timeout=30)
    if (result.returncode, result.stdout, result.stderr) != (7, b"", b""):
        raise AssertionError(f"{label}: {result.returncode}, {result.stdout!r}, {result.stderr!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    qq = str(args.qq.resolve())
    settings = {**os.environ, "QQ_STD": str(ROOT / "std")}
    with tempfile.TemporaryDirectory(prefix="qq_range_fallback_") as directory:
        work = Path(directory)
        source = work / "range_lock.qq"
        runner = work / "run.cjs"
        expected = -2 if interpreter_locks(qq) else -3
        source.write_text(SOURCE.lstrip().format(expected=expected) + " 7\n", encoding="utf-8")
        expect_fallback([qq, "run", "-t", "interp", "--strict-borrows", str(source)],
                        "Selfhost interpreter", settings)
        print("PASS Selfhost interpreter evaluates arguments before checking the descriptor")
        node = shutil.which("node")
        if node is None:
            print("SKIP Wasm byte-range fallback execution needs Node")
            return
        source.write_text(SOURCE.lstrip().format(expected=-3) + WASM_VALIDATION, encoding="utf-8")
        runner.write_text(RUNNER, encoding="utf-8")
        for target in ("wasm32", "wasm32-wasi"):
            for flags in ([], ["--release"]):
                mode = "release" if flags else "development"
                wasm = work / f"{target}-{mode}.wasm"
                cmd = [qq, "build", *flags, "--verify-output", "-t", target,
                       "-o", str(wasm), str(source)]
                subprocess.run(cmd, env=settings, check=True, timeout=60)
                expect_fallback([node, "--no-warnings", runner, target, wasm],
                                f"{target} {mode}", settings)
                print(f"PASS {target} {mode} evaluates and validates byte-range lock arguments")


if __name__ == "__main__":
    main()
