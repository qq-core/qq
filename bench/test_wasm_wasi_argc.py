#!/usr/bin/env python3
"""Check argument parity and verified WASI initialization in both build profiles."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from direct_host import direct_runner
from direct_linux import TARGETS
from test_verify_programs import source_facts, verify
from verify_receipts import build_probe

ROOT = Path(__file__).resolve().parents[1]
WASI = "wasm32-wasi"
EMPTY = """
import std/os
main() uses io:
 for _..2: assert(arg(0)==""&&os.env("A")==none)
"""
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

const [countPath, mixedPath, emptyPath, ...tail] = process.argv.slice(1);
const args = ['guest', ...tail];
function check(path, args, fault = '') {
  const mod = new WebAssembly.Module(readFileSync(path));
  const names = WebAssembly.Module.imports(mod).map(i => i.name);
  const inputs = ['args_sizes_get'];
  if (path !== countPath) inputs.push('args_get');
  if (path === emptyPath) inputs.push('environ_sizes_get', 'environ_get');
  assert.deepEqual(names.sort(), [...inputs, 'fd_write', 'proc_exit'].sort());
  const wasi = new WASI({version: 'preview1', args, env: {}, returnOnExit: true});
  const host = wasi.wasiImport;
  const calls = [];
  for (const name of inputs) {
    const get = host[name];
    host[name] = (a, b) => {
      calls.push(name);
      if (fault === name) return 29;
      const rc = get(a, b);
      const view = new DataView(inst.exports.memory.buffer);
      if (fault === 'count') view.setUint32(a, 0x1ffffff1, true);
      if (fault === 'bytes') view.setUint32(b, 0x7fffffdf, true);
      return rc;
    };
  }
  const inst = new WebAssembly.Instance(mod, {wasi_snapshot_preview1: host});
  const initial = inst.exports.memory.buffer.byteLength;
  if (fault) assert.throws(() => wasi.start(inst), WebAssembly.RuntimeError);
  else assert.equal(wasi.start(inst), 0);
  const reads = ['args_sizes_get'];
  if (path === mixedPath && fault !== 'args_sizes_get') reads.push('args_get');
  if (path === emptyPath) reads.push('environ_sizes_get');
  assert.deepEqual(calls, reads);
  if (path !== mixedPath) assert.equal(inst.exports.memory.buffer.byteLength, initial);
}

check(emptyPath, []);
check(countPath, []);
check(countPath, Array(32).fill('x'.repeat(16 * 1024)));
for (const fault of ['args_sizes_get', 'count', 'bytes']) check(countPath, args, fault);
check(mixedPath, args);
for (const fault of ['args_sizes_get', 'args_get']) check(mixedPath, args, fault);
"""


def run(label, *command, expected=None):
    result = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=60)
    if result.returncode or result.stderr or (expected is not None and result.stdout != expected):
        raise ValueError(f"{label} exited {result.returncode} with stdout {result.stdout!r} "
                         f"and stderr {result.stderr!r}")


def check_argv(qq, qqc, clang, source, probe, folder, release):
    flags = ("--release",) if release else ()
    for name, stem, compiler in (("Stage 0", "stage0", qqc), ("Selfhost", "selfhost", qq)):
        run(f"{name} interpreter", compiler, "run", *flags, "-t", "interp", source, "--", *ARGS, expected=OUTPUT)
        c, binary = folder / f"{stem}.c", folder / f"{stem}-c11"
        run(f"{name} emits C11", compiler, "build", *flags, "-t", "c11", "-o", c, source)
        run(f"{name} links C11", clang, "-std=c11", "-O2", c, "-lm", "-pthread", "-o", binary)
        run(f"{name} C11", binary, *ARGS, expected=OUTPUT)

    reference = None
    for target in (*TARGETS, "wasm32", WASI):
        output = folder / target
        proof, _ = verify(qq, source, target, output=output, probe=probe, release=release)
        reference = source_facts(proof, reference, source, target)
        if target in TARGETS:
            runner = direct_runner(target, ROOT)
            if runner is None:
                raise ValueError(f"missing native host or emulator for {target}")
            run(target, *runner, output, *ARGS, expected=OUTPUT)
    # The CLI builds fresh images for its Node runtimes. WASI runs the checked files below.
    for target in ("wasm32", "web"):
        run(f"{target} Node runtime", qq, "run", *flags, "-t", target, source, "--", *ARGS, expected=OUTPUT)
    return folder / WASI


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--wasmtime", default=shutil.which("wasmtime"))
    args = parser.parse_args()
    qq, qqc = args.qq.resolve(), args.qqc.resolve()
    if qq.samefile(qqc):
        parser.error("pass distinct Stage 0 and Selfhost compilers")
    node = shutil.which("node")
    clang = shutil.which("clang") or shutil.which("cc")
    if node is None or clang is None:
        parser.error("the argument matrix requires Node.js and a C compiler")
    os.environ.update(QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq_wasi_argv_") as tmp:
        root = Path(tmp)
        for stem, source in (("count", COUNT), ("mixed", MIXED), ("empty", EMPTY)):
            (root / f"{stem}.qq").write_text(source, encoding="utf-8")
        probe = build_probe(qq, ROOT, root, os.environ, direct=direct_runner("x86_64-linux", ROOT) == ())
        for profile, release in (("dev", False), ("release", True)):
            folder = root / profile
            folder.mkdir()
            mixed = check_argv(qq, qqc, clang, root / "mixed.qq", probe, folder, release)
            count, empty = folder / "count.wasm", folder / "empty.wasm"
            for output in (count, empty):
                verify(qq, root / f"{output.stem}.qq", WASI, output=output, probe=probe, release=release)
            run("Node WASI", node, "--no-warnings", "-e", PROBE, count, mixed, empty, *ARGS,
                expected=b"0\n32\n" + OUTPUT)
            if args.wasmtime:
                run("Wasmtime count-only", args.wasmtime, "run", count, *ARGS, expected=b"4\n")
                run("Wasmtime mixed", args.wasmtime, "run", mixed, *ARGS, expected=OUTPUT)
            hosts = "Node and Wasmtime" if args.wasmtime else "Node"
            print(f"PASS {profile} argument parity, seven receipt replays, and WASI execution under {hosts}",
                  flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"FAIL {error}")
