#!/usr/bin/env python3
"""Compare Fixed transitions and backing slots with a Python model under QEMU."""

from collections import Counter
import random
import struct

from raw_qemu import run_suite, suite_args

CAPS = (3, 0, 1, 2, 4)
RESERVE, EXTEND, PUSH, POP, CLEAR = range(5)
OK, OOM, EMPTY = 252, 253, 254
WIDTH = 13
STEPS = 128
REJECTED_EXTEND_STEP = 7
TYPES = {"riscv32-raw": "<uint>", "thumbv7em-raw": "<fixture.Cell>", "aarch64-raw": "<fixture.Cell>"}


def sequence(cap):
    def extend(values):
        items = tuple(values)
        return EXTEND, len(items), items

    yield from (
        (RESERVE, 0, ()), (RESERVE, 255, ()), (POP, 0, ()), (CLEAR, 0, ()),
        extend(()), extend(range(11, 11 + max(0, cap - 1))), extend((18, 19)),
        (PUSH, 0, (20,)), (PUSH, 0, (21,)), (RESERVE, 1, ()), (RESERVE, 0, ()),
        extend(()), (POP, 0, ()), (POP, 0, ()), (CLEAR, 0, ()),
        extend(range(80, 80 + cap)), (CLEAR, 0, ()), (POP, 0, ()), (CLEAR, 0, ()), (RESERVE, 0, ()),
    )
    rng = random.Random(0x7161 + cap)
    for _ in range(STEPS - 23):
        op = rng.choice((RESERVE, EXTEND, EXTEND, PUSH, POP, CLEAR))
        if op == RESERVE:
            yield op, rng.choice((0, 1, 2, 3, 4, 5, 255)), ()
        elif op == EXTEND:
            yield extend(rng.randrange(1, 220) for _ in range(rng.randrange(6)))
        elif op == PUSH:
            yield op, 0, (rng.randrange(1, 220),)
        else:
            yield op, 0, ()
    yield (CLEAR, 0, ())
    yield extend(range(80, 80 + cap))
    yield (CLEAR, 0, ())


def tables():
    data = bytearray(struct.pack("<Q", STEPS))
    checkpoint = bytearray(struct.pack("<Q", REJECTED_EXTEND_STEP))
    coverage = Counter()
    for cap in CAPS:
        live = []
        backing = list(range(224, 228))
        for step, (op, arg, items) in enumerate(sequence(cap), start=1):
            size = len(live)
            room = cap - size
            result = OK
            if op == RESERVE:
                request = (1 << 64) - 1 if arg == 255 else arg
                if request > room:
                    result = OOM
            elif op in (PUSH, EXTEND):
                if len(items) > room:
                    result = OOM
                    if op == EXTEND and room:
                        coverage["rejected with spare"] += 1
                else:
                    live.extend(items)
                    backing[size:len(live)] = items
                    if op == EXTEND and items and len(live) == cap:
                        coverage["exact extend"] += 1
            elif op == POP:
                if live:
                    result = live.pop()
                    backing[len(live)] = 0  # Popping makes no promise about that slot.
                else:
                    result = EMPTY
            else:
                live.clear()
            if backing[:len(live)] != live:
                raise ValueError(f"backing slots disagree with the model at capacity {cap}, row {step}")
            row = (op, arg, *items, *([0] * (5 - len(items))), result, len(live), *backing)
            data.extend(row)
            if step <= REJECTED_EXTEND_STEP:
                checkpoint.extend(row)
            if step == REJECTED_EXTEND_STEP and (op, result) != (EXTEND, OOM):
                raise ValueError(f"expected an extend rejection at capacity {cap}, row {step}")
    if not all(coverage[key] for key in ("rejected with spare", "exact extend")):
        raise ValueError(f"extend coverage is incomplete: {coverage}")
    count = len(CAPS) * STEPS
    if len(data) != 8 + count * WIDTH:
        raise ValueError(f"incorrect model table size: {len(data)} bytes for {count} rows")
    trials = [(f"{count} Fixed transitions", data, 0), ("buffer guards after rejected extend", checkpoint, 0)]
    for row, slot in ((REJECTED_EXTEND_STEP, 2), (count, 0)):
        broken = data.copy()
        at = 8 + (row - 1) * WIDTH + 9 + slot
        if broken[at] <= 1:
            raise ValueError(f"altered row {row} must target a checked backing slot, got {broken[at]} at slot {slot}")
        broken[at] ^= 1
        trials.append((f"wrong backing slot at row {row}", broken, row * 16 + 5))
    return trials


def main():
    run_suite(suite_args(__doc__), "bounded-alloc-sequences", tables(), "bounded_alloc_sequence.qq", TYPES)


if __name__ == "__main__":
    main()
