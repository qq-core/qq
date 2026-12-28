#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check wrapping signed arithmetic and zero-divisor goals in the source verifier."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SIGNED_TYPES = (("i8", 8), ("i16", 16), ("i32", 32), ("int", 64))
EXPECTED = b"-9223372036854775808\n-128\n0\n-32768\n0\n-2147483648\n0\n-9223372036854775808\n0\n29\n17\n"
NODE_WASI = """
const {readFileSync} = require('node:fs')
const {WASI} = require('node:wasi')
const wasi = new WASI({version: 'preview1', returnOnExit: true})
const moduleBytes = new WebAssembly.Module(readFileSync(process.argv[1]))
const instance = new WebAssembly.Instance(moduleBytes, {wasi_snapshot_preview1: wasi.wasiImport})
process.exitCode = wasi.start(instance)
"""


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def wrapping_source():
    for ty, bits in SIGNED_TYPES:
        minimum = f"min_{ty}"
        yield f"{minimum} = (-{(1 << (bits - 1)) - 1} - 1) as {ty}"
        for kind, op, value in (("div", "/", minimum), ("mod", "%", "0")):
            yield f"{kind}_{ty}(a, d {ty}) {ty} req a == {minimum} req d == -1 ens ret == {value}: a {op} d"
    yield from (
        "nonzero(a int) int: a / -1",
        "maybe(a, d int) int: a / d",
        "",
        "assigned() int ens ret == min_int:",
        " q = min_int",
        " q /= -1",
        " r = min_int",
        " r %= -1",
        " q + r",
        "",
        "flow(a, d int, select bool) uint req a == min_int req d == -1:",
        " items = [17, 29]",
        " if select:",
        "  r = a % d",
        "  assert(r == 0)",
        "  return items[(r as uint) + 1]",
        " items[0]",
        "",
    )


def verify(qq, cwd, name, source, code):
    path = cwd / f"{name}.qq"
    path.write_text(source, encoding="utf-8")
    goals = cwd / f"{name}-goals"
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    args = [qq, "verify", "--json", "--smt-dir", goals.name, path.name]
    result = subprocess.run(args, cwd=cwd, env=settings, text=True, capture_output=True, timeout=20)
    require(result.returncode == code and not result.stderr, result)
    return json.loads(result.stdout), goals


def check_zero_goal(goals, fn, op, divisor):
    paths = sorted(goals.glob(f"{fn}_{op}_s*.smt2"))
    require(len(paths) == 1, paths)
    text = paths[0].read_text(encoding="utf-8")
    expected = f"(assert (not (distinct {divisor} #x0000000000000000)))"
    require(text.splitlines()[-3:] == [expected, "(check-sat)", "(exit)"], text)


def check(qq, cwd):
    wrapping, goals = verify(qq, cwd, "wrapping", "\n".join(wrapping_source()), 0)
    rows = Counter((r["fn"], r["kind"], r["status"]) for r in wrapping["obligations"] if r["kind"] != "req")
    expected = Counter({
        ("nonzero", "div", "proved"): 1,
        ("maybe", "div", "unknown"): 1,
        ("assigned", "div", "proved"): 1,
        ("assigned", "mod", "proved"): 1,
        ("assigned", "ens", "proved"): 1,
        ("flow", "mod", "proved"): 1,
        ("flow", "assert", "proved"): 1,
        ("flow", "bounds", "proved"): 2,
    })
    for ty, _ in SIGNED_TYPES:
        for op in ("div", "mod"):
            fn = f"{op}_{ty}"
            expected[fn, op, "proved"] = 1
            expected[fn, "ens", "proved"] = 1
            check_zero_goal(goals, fn, op, "v_1")
    check_zero_goal(goals, "maybe", "div", "v_1")
    require(rows == expected, (rows - expected, expected - rows))
    require((wrapping["disproved"], wrapping["unknown"]) == (0, 1), wrapping)

    zero, goals = verify(qq, cwd, "zero", "zero_div(a int) int: a / 0\nzero_mod(a int) int: a % 0\n", 1)
    require(zero["disproved"] == 2 and zero["unknown"] == 0, zero)
    rows = {(r["fn"], r["kind"], r["status"], r["detail"]) for r in zero["obligations"]}
    for op in ("div", "mod"):
        fn = f"zero_{op}"
        rows.remove((fn, op, "disproved", "division by zero"))
        check_zero_goal(goals, fn, op, "#x0000000000000000")
    require(not rows, rows)


def runtime_source():
    calls = [" print_i(assigned())"]
    for ty, _ in SIGNED_TYPES:
        for op in ("div", "mod"):
            calls.append(f" print_i({op}_{ty}(min_{ty}, -1) as int)")
    calls.extend((" print_u(flow(min_int, -1, true))", " print_u(flow(min_int, -1, false))"))
    return "\n".join((*wrapping_source(), "main() uses io:", *calls, ""))


def check_runtime(qq, cwd, cc, wasi_runner):
    source = cwd / "run_wrapping.qq"
    source.write_text(runtime_source(), encoding="utf-8")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")

    def run(*args, expected=b""):
        result = subprocess.run(args, cwd=cwd, env=settings, capture_output=True, timeout=60)
        require((result.returncode, result.stdout, result.stderr) == (0, expected, b""), result)

    for profile in ((), ("--release",)):
        c_file = cwd / "wrapping.c"
        exe = cwd / "wrapping.exe"
        wasm = cwd / "wrapping.wasm"
        run(qq, "build", *profile, "-t", "c11", "-o", c_file, source)
        run(cc, "-std=c11", "-O2", c_file, "-lm", "-o", exe)
        run(exe, expected=EXPECTED)
        run(qq, "build", *profile, "-t", "wasm32-wasi", "--verify-output", "-o", wasm, source)
        run(*wasi_runner, wasm, expected=EXPECTED)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--cc", default=shutil.which("clang") or "cc")
    parser.add_argument("--wasmtime", type=Path)
    args = parser.parse_args()
    if args.wasmtime:
        wasi_runner = (args.wasmtime.resolve(), "run")
    elif node := shutil.which("node"):
        wasi_runner = (node, "--no-warnings", "-e", NODE_WASI)
    else:
        parser.error("WASI execution requires Node.js or --wasmtime")
    with tempfile.TemporaryDirectory(prefix="qq-verify-signed-division-") as temporary:
        work = Path(temporary).resolve()
        check(args.qq.resolve(), work)
        check_runtime(args.qq.resolve(), work, args.cc, wasi_runner)
    print("Signed division and remainder preserve wrapping facts and check zero divisors")


if __name__ == "__main__":
    main()
