#!/usr/bin/env python3
"""Compare raw checked arithmetic with Python across integer and overflow boundaries."""

from itertools import product
from operator import add, mul, sub
import struct

from raw_qemu import run_suite, suite_args

SIGN = 1 << 63
MASK = (1 << 64) - 1
WORD = 1 << 32
EDGE = (0, 1, 3, WORD - 1, WORD, WORD + 1, SIGN - 1)
UNSIGNED = (*EDGE, MASK // 3, MASK // 3 + 1, SIGN, MASK)
SIGNED = (*EDGE, -1, -3, -WORD, -SIGN, -SIGN + 1)
COUNT = struct.Struct("<Q")
ROW = struct.Struct("<5Q")


def quotient(a, b):
    q = abs(a) // abs(b)
    return -q if (a < 0) != (b < 0) else q


def rows():
    for op, apply in enumerate((add, sub, mul, add, sub, mul, None, quotient, None)):
        signed = op >= 3
        lo, hi = (-SIGN, SIGN - 1) if signed else (0, MASK)
        values = SIGNED if signed else UNSIGNED
        pairs = ((a, 0) for a in values) if op == 6 else product(values, repeat=2)
        for a, b in pairs:
            if op >= 7 and (b == 0 or (a, b) == (-SIGN, -1)):
                value = None
            elif op == 6:
                value = -a
            elif op == 8:
                value = a - quotient(a, b) * b
            else:
                value = apply(a, b)
            if value is not None and not lo <= value <= hi:
                value = None
            yield op, a & MASK, b & MASK, int(value is not None), (value or 0) & MASK


def tables():
    expected = list(rows())
    vectors = COUNT.pack(len(expected)) + b"".join(ROW.pack(*row) for row in expected)
    carry = expected.index((0, WORD - 1, 1, 1, WORD))
    overflow = expected.index((3, SIGN - 1, 1, 0, 0))
    result = [(f"{len(expected)} reference rows", vectors, 0)]
    for name, index, wrong in (("missing carry", carry, 0), ("wrapped signed overflow", overflow, SIGN)):
        broken = bytearray(vectors)
        ROW.pack_into(broken, COUNT.size + ROW.size * index, *expected[index][:3], 1, wrong)
        result.append((name, broken, index + 1))
    return result


if __name__ == "__main__":
    run_suite(suite_args(__doc__), "checked arithmetic", tables(), "raw_checked_arithmetic.qq")
