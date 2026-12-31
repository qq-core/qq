#!/usr/bin/env python3
"""Check overlap, argument evaluation and fixed-count copy lowering on x86-64."""
from __future__ import annotations

import argparse
import json
import platform
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-linux"
PROGRAM = r"""
const NamedWidth uint = 31
struct Order: seen uint

stamp(st *Order, digit uint) uint:
 st.seen = st.seen * 10 + digit
 digit

fixed_array(st *Order) byte[11]:
 st.seen = st.seen * 10 + 3
 out byte[11]
 out

copy_zero(dst *byte, src const *byte, st *Order):
 trust { memcpy(dst + stamp(st, 1), src + stamp(st, 2), 0) }
copy_fixed(dst *byte, src const *byte, st *Order):
 trust { memcpy(dst + stamp(st, 1), src + stamp(st, 2), fixed_array(st).len) }
copy_dynamic(dst *byte, src const *byte, n uint):
 trust { memcpy(dst, src, n) }

initial(i uint) byte: (i * 31 + i / 7 + 5) as byte
reset(a []byte):
 for i..a.len: a[i] = initial(i)
check(a const []byte, dst, src, n uint):
 for i..a.len:
  origin = if i >= dst && i < dst + n: i - dst + src else: i
  assert(a[i] == initial(origin))
"""
INLINE_RECORDS = {33: True, 48: True, 49: False, 56: True, 57: False, 64: True, 65: False}
WIDTHS = {1: "1", 15: "15", 31: "NamedWidth", 32: "32", 33: "33"}


def source() -> str:
    helpers = [
        f"copy_{n}(dst *byte, src const *byte): trust {{ memcpy(dst, src, {count}) }}"
        for n, count in WIDTHS.items()
    ]
    calls = [
        f" reset(a[..]); trust {{ copy_{n}(a.ptr + {dst}, a.ptr + {src}) }}; check(a[..], {dst}, {src}, {n})"
        for n in WIDTHS for dst, src in ((7, 3), (3, 7), (3, 3))
    ]
    for n in INLINE_RECORDS:
        helpers.append(f"""
struct Row{n}: data byte[{n}]
record_{n}(dst *byte, src const *byte, st *Order):
 off = stamp(st, 1)
 trust: store((dst + off) as *Row{n}, load(src as const *Row{n}))
""")
        for dst, src in ((7, 3), (3, 7)):
            calls.append(f""" reset(a[..])
 trust: record_{n}(a.ptr + {dst - 1}, a.ptr + {src}, &order)
 check(a[..], {dst}, {src}, {n})""")
    return "\n".join((PROGRAM, *helpers, """
main():
 a byte[80]
 order = Order{0}
 reset(a[..]); trust { copy_zero(a.ptr, a.ptr + 5, &order) }
 check(a[..], 1, 7, 0); assert(order.seen == 12)
 order.seen = 0
 reset(a[..]); trust { copy_fixed(a.ptr + 5, a.ptr, &order) }
 check(a[..], 6, 2, 11); assert(order.seen == 123)
 reset(a[..]); trust { copy_dynamic(a.ptr + 3, a.ptr + 7, 29) }; check(a[..], 3, 7, 29)
""", *calls, ""))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = ap.parse_args()
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        print("SKIP x86-64 Linux execution required")
        return 0
    with tempfile.TemporaryDirectory(prefix="qq_x64_constant_copy_") as tmp:
        src, exe, receipt = (Path(tmp) / name for name in ("copy.qq", "copy", "receipt.json"))
        src.write_text(source())
        subprocess.run([args.qq.resolve(), "build", "--release", "--profile", "-t", TARGET,
                        "--verify-output", "--receipt", receipt, "-o", exe, src],
                       check=True, timeout=60, cwd=ROOT)
        if not json.loads(receipt.read_text())["backend_verified"]:
            raise AssertionError("output verifier did not run")
        subprocess.run([exe], check=True, timeout=10)
        print("PASS overlapping copies, unchanged bytes and argument order", flush=True)
        asm = subprocess.check_output(["objdump", "-d", exe], text=True, timeout=10)
        parts = re.split(r"^[0-9a-f]+ <([^>]+)>:\s*$", asm, flags=re.M)
        functions = dict(zip(parts[1::2], parts[2::2]))
        expected = {f"copy_{n}": int(n > 32) for n in WIDTHS}
        expected.update(copy_zero=2, copy_fixed=4, copy_dynamic=1)
        for name, count in expected.items():
            calls = len(re.findall(r"\bcallq?\b", functions[name]))
            if calls != count:
                raise AssertionError(f"{name} emitted {calls} calls, expected {count}")
        for n, inline in INLINE_RECORDS.items():
            body = functions[f"record_{n}"]
            if ("<__qq_rt_memmove>" not in body) != inline:
                raise AssertionError(f"unexpected record copy at {n} bytes:\n{body}")
        print("PASS inline limits for fixed byte counts and record transfers")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
