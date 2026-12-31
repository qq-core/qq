#!/usr/bin/env python3
"""Run focused standard-library inline tests across distinct execution targets."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys

if __package__:
    from .direct_host import direct_runner, unique_fields
else:
    from direct_host import direct_runner, unique_fields

ROOT = Path(__file__).resolve().parents[1]
SORT_CASES = {
    "tests/qq/sort_inline_keys.qq": (
        "sort_by_key preserves inline key ordering and every record",
        "inline string keys can be empty, duplicate, and read through a capturing callback",
        "sort_by_key preserves owning elements with inline string keys",
        "sort_by_key keeps standalone strings and scalar keys supported",
    ),
    "tests/qq/sort_sparse_buckets.qq": (
        "sparse signed histograms preserve sign order, fixed bits, and slice edges",
    ),
    "tests/qq/sort_scalar_capture.qq": (
        "sort by scalar keys with a separate mutable capture",
    ),
    "tests/qq/sort_total.qq": (
        "float sorting and searches distinguish signed zeros and NaN payloads",
        "f32 NaNs cannot hide inversions",
    ),
}
CASES = {
    **SORT_CASES,
    "std/http_tls.qq": (
        "invalid HTTPS fields are rejected before loading a CA or connecting",
        "a connection address must be numeric before CA loading",
        "unsupported IPvFuture literals fail before CA loading",
    ),
    "std/gzip_enc.qq": (
        "deflate and gzip encoder basics",
        "dynamic Huffman is selected when skewed literals repay its header",
        "incremental gzip drains a block before finish and resets",
        "one-shot compression keeps the destination when the winning stream fits",
    ),
    "std/crypto.qq": (
        "sha256 NIST FIPS 180-4 vectors",
        "hmac-sha256 RFC 4231 and hkdf RFC 5869",
        "ct_eq, ct_zero, hex, and RFC 4648 base64/base64url",
        "safe ct_zero_slice and ct_zero_val wipe secrets without mem effect",
    ),
    "std/bytes.qq": (
        "Reader matches Writer and leaves position unchanged on short input",
        "bytes endian, Writer, and slices",
        "search unaligned bytes, high bits and CRC-32",
        "short reads at the end of uint do not commit",
        "24-bit fields reject short and wrapped offsets",
    ),
    "std/errors.qq": (
        "error chain keeps the cause and appends context outermost first",
        "error messages survive input reuse and buffer growth",
    ),
    "std/stats.qq": (
        "stats keeps stable moments and rejects non-finite samples",
        "stats keeps the mean finite when a finite delta overflows",
        "stats merge matches one pass and handles empty sides",
        "stats rejects sample count overflow in merge and push",
        "stats merge preserves finite moments across an overflowing square",
    ),
    "std/iter.qq": (
        "chunks keep a short final slice",
        "windows advance one item and omit incomplete tails",
        "empty, zero and oversized widths",
    ),
    "std/math_f32.qq": (
        "f32 abs min max clamp rounding fract",
        "f32 lerp and smoothstep",
        "f32 trig inverse trig hypot exp ln pow accuracy and edge cases",
    ),
    "tests/qq/math_f32_abs_bits.qq": (
        "f32 absolute value changes only the sign bit",
        "f32 clamp preserves NaN words and signed zero order",
        "f32 clamp orders adjacent subnormal and normal values",
    ),
    "std/decimal.qq": (
        "decimal exact arithmetic, parsing, rounding modes, and 128-bit range",
        "decimal word boundaries, padded blocks and exponent cancellation",
        "decimal exact results despite intermediate overflow",
    ),
    "std/str_float.qq": (
        "fixed writes to the tail of caller storage",
    ),
}
SOURCES = tuple(CASES)
EXPECTED = Counter((path, name) for path, names in CASES.items() for name in names)
# Stage 0 reports the TLS cases as requiring native execution.
INTERPRETER_SOURCES = tuple(path for path in SOURCES if path != "std/http_tls.qq")
INTERPRETER_EXPECTED = Counter({case: count for case, count in EXPECTED.items() if case[0] in INTERPRETER_SOURCES})


def sort_selection():
    # The sparse histogram file has no match. The inline key driver selects tests 0, 2 and 3.
    pattern = "sort"
    selected = Counter((path, name) for path, names in SORT_CASES.items() for name in names if pattern in name)
    return ("-k", pattern, *SORT_CASES), selected


def linux_runnable(target: str) -> bool:
    if direct_runner(target, ROOT, test_driver=True) is not None:
        return True
    if not sys.platform.startswith("linux"):
        return False
    # The kernel can handle the binary even without a QEMU executable on PATH.
    binfmt_dir = Path("/proc/sys/fs/binfmt_misc")
    arch = target.removesuffix("-linux")
    try:
        enabled = (binfmt_dir / "status").read_text(encoding="utf-8").strip() == "enabled"
        handler = (binfmt_dir / f"qemu-{arch}").read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    return enabled and bool(handler) and handler[0].strip() == "enabled"


def check(compiler: Path, target: str, strict: bool, sources=SOURCES, expected=EXPECTED,
          *, timeout: int = 120, verify: bool = False, release: bool = True) -> int:
    # Keep independent receipts for sibling fixtures. SDK roots already run separately.
    offset = 2 if sources and sources[0] == "-k" else 0
    files = sources[offset:]
    if verify:
        selected = {path for path, _ in expected}
        if (not selected or len(set(files)) != len(files) or not selected <= set(files)
                or (not offset and len(selected) != len(files))):
            raise ValueError(f"inconsistent fixture selection: {files}")
        parents = {Path(path).parent for path in files}
        if len(files) > 1 and len(parents) == 1 and Path("std") not in parents:
            return sum(_check(compiler, target, strict, (*sources[:offset], path),
                              Counter({k: n for k, n in expected.items() if k[0] == path}),
                              timeout, verify, release) for path in files)
    return _check(compiler, target, strict, sources, expected, timeout, verify, release)


def _check(compiler, target, strict, sources, expected, timeout, verify, release):
    flags = ("--release",) if release else ()
    command = [str(compiler.resolve()), "test", "--json", *flags, "--warn-leaks", "-t", target]
    if verify:
        command.extend(("--no-cache", "--verify-output"))
    if strict:
        command.append("--strict-borrows")
    command.extend(sources)
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), PYTHONOPTIMIZE="0")
    try:
        result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True,
                                timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"{compiler.name} {target} timed out") from error
    if result.returncode or result.stderr:
        raise ValueError(f"{compiler.name} {target} failed\n{result.stdout}{result.stderr}")
    try:
        report = json.loads(result.stdout, object_pairs_hook=unique_fields)
        cases = report.get("cases", []) if not expected else report["cases"]
        if not isinstance(cases, list) or any(not isinstance(case, dict) for case in cases):
            raise ValueError("cases must be a list of objects")
        actual = Counter((case.get("file"), case.get("name")) for case in cases)
        total = report["total"]
        passed = report["passed"]
        failed = report["failed"]
        skipped = report.get("skipped", 0)
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"{compiler.name} {target} emitted malformed test JSON: {error}\n{result.stdout}") from error
    if any(type(value) is not int for value in (total, passed, failed, skipped)):
        raise ValueError(f"{compiler.name} {target} emitted non-integer test counts: {report}")
    if verify:
        drivers = len({path for path, _ in expected})
        count = report.get("verified_drivers")
        if (report.get("target") != target or report.get("release") is not release
                or (report.get("backend_verified") is not True if drivers else "backend_verified" in report)
                or type(count) is not int or count != drivers):
            profile = "release" if release else "dev"
            raise ValueError(f"{compiler.name} {target} expected {drivers} verified {profile} drivers: {report}")
    expected_total = sum(expected.values())
    if (actual != expected or total != expected_total or passed != expected_total
            or failed != 0 or skipped != 0
            or any(case.get("ok") is not True or case.get("skipped", False) is not False for case in cases)):
        raise ValueError(f"{compiler.name} {target} incomplete fixture report: {report}")
    return expected_total


def check_linux(compiler: Path, label: str, sources, expected, *, required=("x86_64-linux",),
                release: bool = True) -> None:
    for target in ("x86_64-linux", "aarch64-linux", "riscv64-linux"):
        if not linux_runnable(target):
            if target in required:
                raise ValueError(f"missing native host or emulator for {target}")
            print(f"SKIP {target} {label} without a native host or emulator", flush=True)
            continue
        count = check(compiler, target, False, sources, expected, verify=True, release=release)
        print(f"PASS Selfhost {target} {count} verified {label}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target" / "release" / "qqc")
    args = parser.parse_args()
    runs = ((args.qqc, "native", False, "Stage 0 native C11"),
            (args.qq, "native", False, "Selfhost native C11"),
            (args.qq, "interp", True, "Selfhost strict interpreter"),
            (args.qq, "wasm32", False, "Selfhost wasm32"))
    for compiler, target, strict, label in runs:
        count = check(compiler, target, strict)
        print(f"PASS {label} {count} cases", flush=True)
    check_linux(args.qq, "inline cases", SOURCES, EXPECTED, required=())
    check_linux(args.qq, "filtered dev sort cases", *sort_selection(), required=(), release=False)
    count = check(args.qqc, "interp", False, INTERPRETER_SOURCES, INTERPRETER_EXPECTED)
    print(f"PASS Stage 0 interpreter {count} cases", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as error:
        print(f"FAIL {error}", file=sys.stderr)
        raise SystemExit(1)
