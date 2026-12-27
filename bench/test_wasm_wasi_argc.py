#!/usr/bin/env python3
"""Check WASI count-only and mixed argument initialization."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
COUNT = """
main() int uses io:
 n=args_len()
 if args_len()!=n: return 1
 print_u(n)
 0
"""
MIXED = """
main() int uses io:
 n=args_len()
 if n!=args_len(): return 1
 print_u(n)
 for i in 1..n: puts(arg(i))
 if args_len()!=n || arg(1)!="\ufefffront" || arg(n)!="": return 2
 if arg(0x1_0000_0001)!="" || arg(0xffff_ffff_ffff_ffff)!="": return 3
 0
"""
ARGS = ["\ufefffront", "", "雪🦊"]
OUTPUT = "4\n\ufefffront\n\n雪🦊\n".encode()

PROBE = r"""
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { WASI } = require('node:wasi');

const [countPath, mixedPath, ...tail] = process.argv.slice(1);
const args = ['guest', ...tail];
function check(path, args, fault = '') {
  const mod = new WebAssembly.Module(readFileSync(path));
  const names = WebAssembly.Module.imports(mod).map(i => i.name);
  const mixed = path === mixedPath;
  assert.deepEqual(names.sort(), ['args_sizes_get', 'fd_write', 'proc_exit', ...(mixed ? ['args_get'] : [])].sort());
  const wasi = new WASI({version: 'preview1', args, returnOnExit: true});
  const host = wasi.wasiImport;
  const { args_sizes_get: sizes, args_get: copy } = host;
  let calls = 0, copies = 0, inst;
  host.args_sizes_get = (n, bytes) => {
    calls++;
    if (fault === 'sizes') return 29;
    const rc = sizes(n, bytes);
    const view = new DataView(inst.exports.memory.buffer);
    if (fault === 'count') view.setUint32(n, 0x1ffffff1, true);
    if (fault === 'bytes') view.setUint32(bytes, 0x7fffffdf, true);
    return rc;
  };
  host.args_get = (...values) => {
    copies++;
    return fault === 'copy' ? 29 : copy(...values);
  };
  inst = new WebAssembly.Instance(mod, {wasi_snapshot_preview1: host});
  const initial = inst.exports.memory.buffer.byteLength;
  if (fault) assert.throws(() => wasi.start(inst), WebAssembly.RuntimeError);
  else assert.equal(wasi.start(inst), 0);
  assert.equal(calls, 1);
  assert.equal(copies, Number(mixed && (!fault || fault === 'copy')));
  if (!mixed) assert.equal(inst.exports.memory.buffer.byteLength, initial);
}

check(countPath, []);
check(countPath, Array(32).fill('x'.repeat(16 * 1024)));
for (const fault of ['sizes', 'count', 'bytes']) check(countPath, args, fault);
check(mixedPath, args);
for (const fault of ['sizes', 'copy']) check(mixedPath, args, fault);
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--wasmtime", default=shutil.which("wasmtime"))
    args = parser.parse_args()
    qq = args.qq.resolve()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))

    def run(*cmd):
        result = subprocess.run(cmd, cwd=root, env=settings, capture_output=True, timeout=60)
        assert result.returncode == 0 and result.stderr == b"", (cmd, result)
        return result.stdout

    if shutil.which("node") is None:
        raise SystemExit("Node.js is required for the WASI argument import check")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, source in [("count", COUNT), ("mixed", MIXED)]:
            (root / f"{name}.qq").write_text(source)
        for profile, flags in [("checked", ()), ("release", ("--release",))]:
            for name in ("count", "mixed"):
                run(qq, "build", *flags, "-t", "wasm32-wasi", "-o", f"{name}.wasm", f"{name}.qq")
            assert run("node", "--no-warnings", "-e", PROBE, "count.wasm", "mixed.wasm", *ARGS) == b"0\n32\n" + OUTPUT
            if args.wasmtime:
                assert run(args.wasmtime, "run", "count.wasm", *ARGS) == b"4\n"
                assert run(args.wasmtime, "run", "mixed.wasm", *ARGS) == OUTPUT
            for target in ("wasm32", "web"):
                assert run(qq, "run", *flags, "-t", target, "mixed.qq", "--", *ARGS) == OUTPUT
            print(f"PASS {profile} WASI argument counts, imports, errors and Node/Web parity")


if __name__ == "__main__":
    main()
