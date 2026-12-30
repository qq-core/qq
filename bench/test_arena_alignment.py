#!/usr/bin/env python3
"""Compare Arena grants, cursors and backing bytes with an address scan under QEMU."""

from collections import Counter
import struct

from raw_qemu import run_suite, suite_args

CAPACITY = 72
ANCHOR = 0x10000
WIDE = 1 << 32
REJECT = 255
ROW = struct.Struct("<QQBBBB4x72s")
START, CURSOR = 17, 18
COVERAGE = {"exact fit", "padded grant", "empty grant at end", "padding rejection before exact fit",
            "wide size rejection", "wide empty grant", "reset"}
MIXED = (
    (3, 1), (2, 8), (0, 32), (1, 4), (4, 16), (1, 64), (2, 3), (0, 0),
    (0, WIDE | 8), (1, WIDE | 8), (0, WIDE), (1, WIDE), (WIDE | 1, 1), (1 << 63, 8),
    ("remaining", 64), ("remaining", 1), (0, 64), (1, 1), None, (2, 32), (0, 16),
)
CASES = tuple((offset, CAPACITY, MIXED) for offset in (1, 7, 15, 31, 32, 61, 63, 64)) + (
    (63, 0, ((0, 64), (1, 1), (0, 3))),
    (61, 7, ((5, 64), (4, 64), (0, 32), None, (7, 1), (0, 64))),
)


def grant(base, cap, cursor, size, align):
    if align.bit_count() != 1 or size > cap - cursor:
        return REJECT
    if size == 0:
        return cursor
    return next((start for start in range(cursor, cap - size + 1) if (base + start) % align == 0), REJECT)


def tables():
    data = bytearray(struct.pack("<Q", len(CASES)))
    covered = Counter()
    controls = {}
    ordinal = 0
    for offset, cap, sequence in CASES:
        base = ANCHOR + offset
        backing = bytearray((23 + 17 * j) % 128 for j in range(offset, offset + cap))
        data.extend(struct.pack("<BBB5x", offset, cap, len(sequence)))
        cursor = 0
        padding_rejected = False
        for step, request in enumerate(sequence):
            ordinal += 1
            old = cursor
            tag = 128 + step
            if request is None:
                size, align, start, cursor = 0, 0, REJECT, 0
                covered["reset"] += 1
            else:
                size, align = request
                if size == "remaining":
                    size = cap - old
                start = grant(base, cap, old, size, align)
                if start != REJECT and size:
                    cursor = start + size
                    backing[start:cursor] = bytes([tag]) * size
                    if cursor == cap:
                        covered["exact fit"] += 1
                        if padding_rejected:
                            covered["padding rejection before exact fit"] += 1
                    if start > old:
                        covered["padded grant"] += 1
                        relative = grant(0, cap, old, size, align)
                        if relative != REJECT and relative != start:
                            controls.setdefault("buffer-relative grant", (len(data) + START, relative, ordinal, 3))
                if start != REJECT and size == 0:
                    if old > 0:
                        controls.setdefault("empty grant at base", (len(data) + START, 0, ordinal, 3))
                    if old == cap and cap:
                        covered["empty grant at end"] += 1
                if size >= WIDE and start == REJECT:
                    covered["wide size rejection"] += 1
                if align >= WIDE and start != REJECT and size == 0:
                    covered["wide empty grant"] += 1
            padding_rejected = request == ("remaining", 64) and size > 0 and start == REJECT
            if padding_rejected:
                controls.setdefault("padding rejection advanced cursor", (len(data) + CURSOR, old + 1, ordinal, 4))
            data.extend(ROW.pack(size, align, request is None, start, cursor, tag, bytes(backing)))
    if covered.keys() != COVERAGE or len(controls) != 3:
        raise ValueError(f"incomplete Arena model: {covered}, controls {tuple(controls)}")
    trials = [(f"{ordinal} Arena transitions", data, 0)]
    for label, (index, value, row, field) in controls.items():
        broken = data.copy()
        if broken[index] == value:
            raise ValueError(f"{label} did not change row {row}")
        broken[index] = value
        trials.append((f"{label} on row {row}", broken, row * 16 + field))
    return trials


if __name__ == "__main__":
    run_suite(suite_args(__doc__), "arena-alignment", tables(), "arena_alignment.qq")
