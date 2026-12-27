#!/usr/bin/env python3
"""Compare Fixed transitions and backing slots with a Python model under RV32 QEMU."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import random
import shutil
import struct
from tempfile import TemporaryDirectory

from direct_host import unique_fields
from test_bounded_alloc_rv32 import boot
from test_rv32_raw_entry import INPUT
from test_thumbv7em import ROOT, VIRT, run
from verify_receipts import check_receipt_schema

CAPS = (3, 0, 1, 2, 4)
RESERVE, EXTEND, PUSH, POP, CLEAR = range(5)
OK, OOM, EMPTY = 252, 253, 254
WIDTH = 13
STEPS = 128
REJECTED_EXTEND_STEP = 7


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
            assert backing[:len(live)] == live
            row = (op, arg, *items, *([0] * (5 - len(items))), result, len(live), *backing)
            data.extend(row)
            if step <= REJECTED_EXTEND_STEP:
                checkpoint.extend(row)
            if step == REJECTED_EXTEND_STEP:
                assert op == EXTEND and result == OOM
    assert all(coverage[key] for key in ("rejected with spare", "exact extend")), coverage
    count = len(CAPS) * STEPS
    assert len(data) == 8 + count * WIDTH
    trials = [(f"{count} Fixed transitions", data, 0), ("buffer guards after rejected extend", checkpoint, 0)]
    for row, slot in ((REJECTED_EXTEND_STEP, 2), (count, 0)):
        broken = data.copy()
        at = 8 + (row - 1) * WIDTH + 9 + slot
        assert broken[at] > 1, (row, slot, broken[at])
        broken[at] ^= 1
        trials.append((f"wrong backing slot at row {row}", broken, row * 16 + 5))
    return trials


TARGET = "riscv32-raw"
DRIVER = f"""import bounded_alloc_sequence as fixture
import board

main() word uses mem mmio:
 result=fixture.run<uint>({INPUT:#x})
 board.init()
 for _..4:
  board.put(result as byte)
  result=result>>8
 board.done()
 0
"""


def check(qq, emulator, work, profile, vectors):
    work.mkdir()
    name = "bounded_alloc_sequence.qq"
    shutil.copyfile(Path(__file__).parent / "fixtures" / name, work / name)
    (work / "board.qq").write_text(VIRT)
    (work / "main.qq").write_text(DRIVER)
    image, receipt = work / "raw.bin", work / "receipt.json"
    flags = (qq, "build", "--freestanding", f"--{profile}", "--stack-limit", "4096", "-t", TARGET)
    run(work, *flags, "--verify-output", "--receipt", receipt, "main.qq", "-o", image)
    report = json.loads(receipt.read_text(), object_pairs_hook=unique_fields)
    check_receipt_schema(report, image, TARGET, True)
    if report["release"] is not (profile == "release") or any(
            report[key] for key in ("reachable_extern_count", "verified_syscalls", "verified_indirect_calls")):
        raise AssertionError(report)
    plain = work / "plain.bin"
    run(work, *flags, "main.qq", "-o", plain)
    if plain.read_bytes() != image.read_bytes():
        raise AssertionError(f"--verify-output changed the RV32 {profile} image")
    if not emulator:
        print(f"PASS RV32 {profile} verified build")
        return
    rows = work / "rows.bin"
    loader = f"loader,file={rows.name},addr={INPUT:#x},force-raw=on"
    for label, data, expected in vectors:
        rows.write_bytes(data)
        actual, stderr = boot(emulator, image, loader=loader)
        if actual != (struct.pack("<I", expected), 0) or stderr:
            raise AssertionError(f"RV32 {profile} {label} expected {expected}, QEMU returned {actual!r} {stderr!r}")
    print(f"PASS QEMU RV32 {profile} bounded allocator, guard checkpoint and two wrong expectations")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-qemu", action="store_true", help="require a full-system QEMU virt boot")
    args = parser.parse_args()
    if not __debug__:
        parser.error("model and receipt checks require Python assertions")
    emulator = shutil.which("qemu-system-riscv32")
    if not emulator:
        if args.require_qemu:
            parser.error("qemu-system-riscv32 is required")
        print("SKIP RV32 QEMU boot, qemu-system-riscv32 unavailable")
    vectors = tables()
    print(f"Checking {vectors[0][0]} per profile")
    os.environ["QQ_STD"] = str(Path(os.environ.get("QQ_STD") or ROOT / "std").resolve())
    with TemporaryDirectory(prefix="qq-bounded-alloc-sequences-") as temp:
        for profile in ("debug", "release"):
            check(args.qq.resolve(), emulator, Path(temp) / profile, profile, vectors)


if __name__ == "__main__":
    main()
