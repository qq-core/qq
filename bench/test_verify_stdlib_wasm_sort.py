#!/usr/bin/env python3
"""Verify and execute both profiles of the Wasm sort workload and inline drivers."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from ci_regressions import expected_test_cases
from direct_host import unique_fields
from test_stdlib_inline import check
from verify_receipts import check_receipt_schema, check_wasm_counts

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "bench/fixtures/verify_stdlib_wasm_sort.qq"
TARGET = "wasm32"
INLINE_SORT = ("std/sort.qq",)
# Each key offset changes the row order. The digits identify the owning payloads.
ROW_RESULTS = (372855641946, 375519466428, 283746556419)
FLOAT_BITS = (0xFFF8_0000_0000_0002, 0xFFF8_0000_0000_0001, 0xFFF0_0000_0000_0000,
              0x8000_0000_0000_0000, 0, 0x7FF0_0000_0000_0000, 0x7FF8_0000_0000_0001,
              0x7FF8_0000_0000_0002)
CASES = ([("row_order", i, str(value)) for i, value in enumerate(ROW_RESULTS)]
         + [("float_bits", i, str(value)) for i, value in enumerate(FLOAT_BITS)]
         + [("row_order", 4, {"trap": 5})])

OBSERVE = """
const calls = JSON.parse(process.argv[1]);
const bytes = require("node:fs").readFileSync(0);
const trapped = {};
let trap;
const env = {trap(code) { trap = code; throw trapped; }};
const guest = new WebAssembly.Instance(new WebAssembly.Module(bytes), {env}).exports;
guest.__qq_init?.();
const results = calls.map(([name, index]) => {
    try {
        return BigInt.asUintN(64, guest[name](index)).toString();
    } catch (error) {
        if (error !== trapped) throw error;
        return {trap};
    }
});
process.stdout.write(JSON.stringify(results));
"""


def build(qq, work, release, settings):
    profile = "release" if release else "dev"
    command = [qq, "build", "-t", TARGET, "--export", "row_order", "--export", "float_bits"]
    if release:
        command.append("--release")
    output = work / f"{profile}.wasm"
    ordinary = work / f"{profile}.ordinary.wasm"
    raw = subprocess.check_output([*command, "--verify-output", "--receipt", "-", "-o", output, SOURCE],
                                  cwd=ROOT, env=settings, timeout=60)
    proof = json.loads(raw, object_pairs_hook=unique_fields)
    check_receipt_schema(proof, output, TARGET, True)
    if proof["release"] is not release:
        raise ValueError(f"{profile} sort receipt has the wrong profile")
    wasm = output.read_bytes()
    check_wasm_counts(wasm, proof)
    subprocess.run([*command, "-o", ordinary, SOURCE], cwd=ROOT, env=settings, check=True, timeout=60)
    if wasm != ordinary.read_bytes():
        raise ValueError(f"{profile} verification changed the sort artifact")
    return proof["source_sha256"], wasm


def check_runtime(node, wasm, profile):
    calls = json.dumps([(name, index) for name, index, _ in CASES])
    raw = subprocess.check_output([node, "-e", OBSERVE, calls], input=wasm, timeout=30)
    actual = json.loads(raw, object_pairs_hook=unique_fields)
    if not isinstance(actual, list) or len(actual) != len(CASES):
        raise ValueError(f"{profile} expected {len(CASES)} sort observations, got {actual!r}")
    for value, (name, index, expected) in zip(actual, CASES):
        if value != expected:
            raise ValueError(f"{profile} {name}({index}) returned {value!r}, expected {expected!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    node = shutil.which("node")
    if node is None:
        parser.error("requires Node.js to execute verified wasm32")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    expected = expected_test_cases(INLINE_SORT)
    if len(expected) < 4 or any(count != 1 for count in expected.values()):
        raise ValueError(f"incomplete inline sort inventory: {expected}")
    with tempfile.TemporaryDirectory(prefix="qq_verified_sort_") as temp:
        reference = None
        for release in (False, True):
            profile = "release" if release else "dev"
            digest, wasm = build(args.qq.resolve(), Path(temp), release, settings)
            if reference is not None and digest != reference:
                raise ValueError("stdlib sort source changed between profiles")
            reference = digest
            check_runtime(node, wasm, profile)
            print(f"PASS {profile} verified wasm32 stdlib sort ({len(CASES)} observations)")
            count = check(args.qq, TARGET, False, INLINE_SORT, expected, verify=True, release=release)
            print(f"PASS {profile} verified wasm32 inline sort ({count} cases)")


if __name__ == "__main__":
    main()
