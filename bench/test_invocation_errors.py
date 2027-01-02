#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Keep test invocation errors distinct from failed cases across SDK layouts."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from seed_fixture import seed_copy

CI_SUITE = "both"


def usage_error(result):
    if result.returncode != 2 or result.stderr or not result.stdout:
        raise AssertionError(result)
    report = json.loads(result.stdout)
    error, = report["errors"]
    if report["ok"] is not False or error["level"] != "error" or not error["msg"]:
        raise AssertionError(report)
    if (error["code"], error["file"], error["line"], error["col"]) != ("E001", "<input>", 1, 1):
        raise AssertionError(error)
    return error["msg"]


def check(exe, root, *, isolated=False):
    def run(*args, cmd="test", status=2):
        p = subprocess.run([exe, cmd, *args], cwd=root, capture_output=True, text=True, timeout=30)
        if p.returncode != status:
            raise AssertionError(p)
        return p

    def usage(*args, cmd="test"):
        return usage_error(run(*args, cmd=cmd))

    def text(*args, cmd="test"):
        p = run(*args, cmd=cmd)
        if not p.stderr or p.stdout:
            raise AssertionError(p)
        return p.stderr.removesuffix("\n")

    bad = '--bad"option'
    expected = text(bad)
    for args in ([bad, "--json"], ["--json", bad], ["--timings", bad, "--json"]):
        if usage(*args) != expected:
            raise AssertionError(args)
    for option in ("-k", "--filter", "-t", "--target", "-L", "-l"):
        # A consumed separator is an operand. A second --json still controls output.
        text(bad, option, "--json")
        for value in ("--", "--json"):
            if usage(bad, option, value, "--json") != expected:
                raise AssertionError((option, value))
    for args in ([], ["-k"], ["-t"], ["-t", "interp", "-l", "m"], ["-l", 'a "b\nc']):
        if usage("--json", *args) != text(*args):
            raise AssertionError(args)
    for cmd in ("test", "t", "d"):
        simd = text("--wasm-simd", cmd=cmd)
        for args in (["--wasm-simd", "--json"], ["--json", "--wasm-simd"]):
            if usage(*args, cmd=cmd) != simd:
                raise AssertionError((cmd, args))
        text(bad, "--", "--json", cmd=cmd)
        text("-k", "--json", bad, cmd=cmd)
        usage("-k", "--json", bad, "--json", cmd=cmd)
    for args in (["--cpu"], ["--min-coverage"], ["--lcov"], ["--affected"], ["--workspace", "a.qq"],
                 ["--doc", "--diff"], ["--coverage", "--doc"], ["--verify-output", "-t", "interp"]):
        if usage(*args, "--json") != text(*args):
            raise AssertionError(args)
    if "ERR" not in usage("--target", "ERR", "--json", "a.qq"):
        raise AssertionError("missing invalid target")
    if not isolated:
        # Compare two delegated invocations. The seed quotes flags differently.
        first = text("--affected", "n", bad)
        if bad not in first or usage("--affected", "n", "a.qq", "b.qq", bad, "--json") != first:
            raise AssertionError("expected only the first error")
    p = run("-t", "interp", "--json", "a.qq", status=1)
    summary = json.loads(p.stdout)
    if summary["total"] != 1 or summary["failed"] != 1 or "errors" in summary:
        raise AssertionError(p)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--qqc", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="test_invocation_") as tmp:
        root = Path(tmp)
        (root / "a.qq").write_text('test "fails": assert(false)\n', encoding="utf-8")
        check(args.qq.resolve(), root)
        check(seed_copy(root / "standalone", args.qqc), root, isolated=True)
        check(seed_copy(root / "pair", args.qqc, forward_to=args.qq), root)
    print("Test invocation errors passed on all three drivers")


if __name__ == "__main__":
    main()
