#!/usr/bin/env python3
"""Run focused standard-library inline tests across distinct execution targets."""
from __future__ import annotations

import argparse
from collections import Counter
import os
from pathlib import Path
import subprocess
import sys

if __package__:
    from .direct_host import direct_runner
    from .verify_receipts import check_test_report
else:
    from direct_host import direct_runner
    from verify_receipts import check_test_report

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TIMEOUT = 120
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
        "large HTTPS uploads borrow the body after the last header record",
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
          *, timeout: int = DEFAULT_TIMEOUT, verify: bool = False, release: bool = True) -> int:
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
    return check_test_report(result.stdout, expected, target, verify=verify, release=release, label=compiler.name)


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


S0_INTERP = ("Stage 0 interp", "qqc", "interp", False)
S0_NATIVE = ("Stage 0 native", "qqc", "native", False)
SH_INTERP = ("Selfhost strict interp", "qq", "interp", True)
SH_NATIVE = ("Selfhost native", "qq", "native", False)
SH_X64 = ("Selfhost x86_64-linux", "qq", "x86_64-linux", False)
SH_A64 = ("Selfhost AArch64 QEMU", "qq", "aarch64-linux", False)

FIXTURES = {
    "catch": ("catch_dedent_tuple", {
        "tests/qq/catch_dedent_tuple.qq": (
            "a dedented tuple follows the last catch arm",
            "catch field chains, indexes and braced calls still work",
        ),
    }, (S0_INTERP, SH_INTERP)),
    "alias": ("err_alias_sites", {
        "selfhost/tests/err_alias_sites.qq": (
            "error alias sites keep source token addresses and file ids",
            "restoring a parser mark preserves only earlier alias sites",
        ),
    }, (S0_NATIVE, SH_NATIVE)),
    "http_host": ("HTTP Host", {
        "tests/qq/http_host.qq": (
            "HTTP rejects malformed Host inbound and on both outbound paths",
            "HTTP accepts valid Host authority values",
            "HTTP persistence respects repeated Connection fields and complete options",
            "malformed Connection options prevent connection reuse",
        ),
    }, (S0_NATIVE, SH_NATIVE, SH_X64), 90),
    "http_url": ("HTTP URL", {
        "tests/qq/http_url_host_resolution.qq": (
            "get_url resolves an unreserved percent escape in the URI host",
            "get_url rejects unsupported IPvFuture before dialing",
        ),
    }, (S0_NATIVE, SH_INTERP, SH_NATIVE, SH_X64, SH_A64), 90),
    # Differential CI already runs these cases on Selfhost native and x64.
    "http_tls": ("http_tls", {
        "tests/qq/http_tls_eof.qq": (
            "TLS HTTP reports clean EOF before request bytes",
            "TLS HTTP reports EOF in a partial request as badhttp",
            "TLS HTTP reads a response body delimited by close_notify",
            "TLS HTTP reports clean EOF before a response status line",
        ),
        "tests/qq/http_tls_pipeline.qq": (
            "TLS HTTP reads preserve a coalesced next request",
        ),
    }, (S0_NATIVE, SH_INTERP, SH_A64)),
    "pool": ("compiler Pool", {
        "selfhost/src/pool_test.qq": (
            "pool rewind restores the bump chunk after adopting a buffer",
            "pool rewind preserves the absence of a bump chunk",
        ),
    }, (("Stage 0 C11", "qqc", "c11", False), SH_NATIVE,
        ("Selfhost strict interpreter", "qq", "interp", True),
        ("Selfhost x86-64", "qq", "x86_64-linux", False))),
    "http_connection": ("http_connection", {
        "tests/qq/http_connection_token_grammar.qq": (
            "outbound Connection options reject malformed token lists before dialing",
        ),
    }, (S0_NATIVE, SH_NATIVE, SH_X64)),
    "json": ("json", {
        "tests/qq/json.qq": (
            "json adversarial RFC 8259 rejections",
            "json cursor leaves failed advances and mismatched delimiters unconsumed",
            "json shortest finite floats and nonfinite rollback",
            "json ArrIter and ObjIter pull iteration with alloc, live views, and error checks",
            "JSON string parsing and validation agree on every single-byte escape and word tail",
            "json raw strings stop at the first flagged byte in each word",
            "json ObjIter keeps raw keys and validates the next separator at word boundaries",
            "json ObjIter scans compact key delimiters across word boundaries",
            "JSON unsigned member spans preserve numeric grammar and overflow",
            "pull reads nested values once and can retry a mismatched type",
            "pull appends decoded keys and restores the prefix on a missing colon",
            "pull borrows the original value and resumes at its delimiter",
            "pull restores unread numbers and string output on failure",
            "pull cannot complete a malformed member, delimiter or document",
            "pull shares the depth budget across typed and skipped values",
        ),
    }, (S0_INTERP, S0_NATIVE, SH_INTERP, SH_NATIVE, SH_X64)),
}


def run_fixture(args: argparse.Namespace, fixture, cases, runs, timeout=DEFAULT_TIMEOUT) -> int:
    try:
        expected = Counter((source, name) for source, names in cases.items() for name in names)
        for label, compiler_kind, target, strict in runs:
            compiler = args.qqc if compiler_kind == "qqc" else args.qq
            count = check(compiler, target, strict, tuple(cases), expected, timeout=timeout)
            print(f"PASS {fixture} {label} {count} cases", flush=True)
    except (KeyError, OSError, ValueError) as error:
        print(f"FAIL {fixture} {error}", file=sys.stderr)
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target" / "release" / "qqc")
    parser.add_argument("--fixture", choices=FIXTURES)
    args = parser.parse_args()
    if args.fixture:
        return run_fixture(args, *FIXTURES[args.fixture])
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
