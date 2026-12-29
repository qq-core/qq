#!/usr/bin/env python3
"""Check RV64 by-value descriptor forwarding and caller frame use."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from direct_host import direct_runner, unique_fields
from mir_test_labels import names
from validate_bins import _objdump_cmd
from verify_receipts import build_probe, check_receipt_schema, replay_counts

ROOT = Path(__file__).resolve().parents[1]
TARGET = "riscv64-linux"
ORDER_FILES = ("selfhost/mir2/order_call_test.qq", "selfhost/mir2/order_test.qq")
SOURCE = """
forward(s str, data const []u16, n uint) uint:
 x = measure(s, data, n)
 x + s.len

measure(s str, data const []u16, n uint) uint:
 if data.len == 0: return s.len + n
 (s[0] as uint) * 100 + s.len * 101 + (data[0] as uint) * 13 + data[2] as uint + n

mut trace uint = 0

choose(s str, n uint) str uses state:
 trace = trace * 10 + n
 s

mark(n uint) uint uses state:
 trace = trace * 10 + n
 n

ordered(s str, data const []u16) uint uses state:
 v = measure(s=s, n=mark(2), data=data)
 v * 10 + trace

reordered(data const []u16) uint uses state:
 trace = 0
 v = measure(n=mark(3), data=data, s=choose("Z", 4))
 v * 100 + trace

take(buf bytes, n uint) uint:
 buf[0] += n as byte
 buf.len * 100 + buf[0] as uint

forward_bytes(buf bytes) uint:
 s = take(buf, 3)
 s + buf[0] as uint

split_view(a, b const []u16) uint:
 a = a[1..]
 a.len * 100 + b.len * 10 + a[0] as uint

same_view(data const []u16) uint:
 split_view(data, data) + data.len * 1000

struct Result: x, y uint
struct Scale: factor uint

Scale.pick(a, b, c, d, e, f, g uint, data const []u16) Result:
 Result{self.factor * (a+b+c+d+e+f+g) + data[0] as uint, data[2] as uint}

stack_args(s *Scale, data const []u16) Result:
 s.pick(1, 2, 3, 4, 5, 6, 7, data)

// Reuse the pointer slot for the final four bytes of a twelve-byte literal.
array_tail() uses io:
 a uint = 3
 print_u(*[&a][0])
 counts byte[5]
 print_u([100 as word,200,300][2] as uint)
 counts[args_len()] = 7
 print_u(counts[args_len()] as uint)

main() uses io state:
 a u16[3] = [11,29,7]
 data const []u16 = a[..]
 print_u(forward("echo", data, 5))
 print_u(ordered("echo", data))
 print_u(reordered(data))
 b byte[3] = [7,11,29]
 v bytes = b[..]
 print_u(forward_bytes(v))
 print_u(same_view(data))
 scale = Scale{3}
 got = stack_args(&scale, data)
 print_u(got.x * 100 + got.y)
 array_tail()
 if args_len() > 1:
  print_u(forward("echo", data[..2], 5))
 print_u(forward("echo", data[..0], 5))
"""

EXPECTED = b"10663\n106562\n925434\n320\n3259\n9507\n3\n300\n7\n13\n"


def check_forwarding(disassembly: str) -> None:
    # The first emitted function passes its two incoming descriptors to measure.
    wrapper, end, _ = disassembly.partition("\tret")
    if not end or not re.search(r"\bjalr?\s", wrapper):
        raise ValueError("forward did not call measure")
    loads = re.findall(r"\bld[ \t]+[^,\n]+,[ \t]*(?:0x)?[08]\(a[01]\)", wrapper)
    if len(loads) > 4:
        raise ValueError(f"forward copied its two by-value arguments again ({len(loads)} loads)")


def build_verified(compiler, probe, source, binary, flags, settings):
    build = [compiler, "build", "-t", TARGET, *flags, source]
    receipt = subprocess.check_output(
        [*build, "--verify-output", "--receipt", "-", "-o", binary], cwd=ROOT, env=settings, timeout=60,
    )
    report = json.loads(receipt, object_pairs_hook=unique_fields)
    check_receipt_schema(report, binary, TARGET, True)
    if report["release"] is not ("--release" in flags):
        raise ValueError(f"{binary.name} has the wrong receipt profile")
    replay_counts(probe, TARGET, binary, report)
    plain = binary.with_suffix(".plain")
    subprocess.run([*build, "-o", plain], cwd=ROOT, env=settings, check=True, timeout=60)
    if binary.read_bytes() != plain.read_bytes():
        raise ValueError(f"{binary.name}: --verify-output changed the RV64 artifact")


def check_runtime(runner, binary, release):
    trap = b"qq trap 0x05 (bounds) at main.qq:8\n" if release else b"qq trap 0x05\n"
    for args, expected in (((), (0, EXPECTED, b"")), (("bounds",), (1, EXPECTED.removesuffix(b"13\n"), trap))):
        result = subprocess.run([*runner, binary, *args], capture_output=True, timeout=15)
        actual = result.returncode, result.stdout, result.stderr
        if actual != expected:
            raise ValueError(f"{binary.name} with {args!r}: expected {expected!r}, got {actual!r}")


def check_order(compiler, profile, settings):
    flags = ("--release",) if profile == "release" else ()
    order = subprocess.run(
        [compiler, "test", "--json", "--no-cache", "-t", TARGET, "--verify-output", *flags, *ORDER_FILES],
        cwd=ROOT, env=settings, capture_output=True, text=True, timeout=60,
    )
    if order.returncode or order.stderr:
        raise ValueError(f"{profile} MIR2 order tests failed\n{order.stdout}{order.stderr}")
    report = json.loads(order.stdout, object_pairs_hook=unique_fields)
    cases = report["cases"]
    expected = Counter((path, name) for path in ORDER_FILES for name in names((ROOT / path).read_bytes()))
    seen = Counter((case["file"], case["name"]) for case in cases)
    if (report["target"] != TARGET or report["release"] is not (profile == "release")
            or report["backend_verified"] is not True or report["verified_drivers"] < 1
            or seen != expected or {path for path, _ in seen} != set(ORDER_FILES)
            or report["failed"] != 0 or report.get("skipped")
            or report["total"] != len(cases) or report["passed"] != len(cases)
            or any(case["ok"] is not True or case.get("skipped") for case in cases)):
        raise ValueError(f"{profile} MIR2 order tests failed\n{order.stdout}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    objdump = _objdump_cmd()
    if runner is None or not Path(objdump).name.startswith("llvm-objdump"):
        tools = "an RV64 runner and llvm-objdump"
        if args.require_emu:
            parser.error(f"{tools} are required")
        print(f"SKIP RV64 descriptor forwarding without {tools}")
        return 0
    compiler = args.qq.resolve()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-rv64-forward-") as temp:
        root = Path(temp)
        source = root / "main.qq"
        source.write_text(SOURCE, encoding="utf-8")
        probe = build_probe(compiler, ROOT, root, settings, direct=direct_runner("x86_64-linux", ROOT) == ())
        for flags, profile in (((), "checked"), (("--release", "-O3"), "release")):
            binary = root / profile
            build_verified(compiler, probe, source, binary, flags, settings)
            check_runtime(runner, binary, profile == "release")
            check_order(compiler, profile, settings)
        asm = subprocess.check_output([objdump, "-d", "--no-show-raw-insn", binary], text=True, timeout=15)
        check_forwarding(asm)
    print("PASS RV64 descriptor forwarding, evaluation order, MIR2 frame initialization, retained checks and verifier replays")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
