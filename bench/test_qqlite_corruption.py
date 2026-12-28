#!/usr/bin/env python3
"""Exercise SQLite page ownership and compare interrupted WAL recovery with SQLite on a seeded corpus."""

import argparse
from functools import partial
import os
from pathlib import Path
import random
import sqlite3
import subprocess
import tempfile

import test_qqlite_durability as wal
import test_qqlite_pages as pages
from qqlite.durability.driver import HERE, ROOT
from qqlite.durability.verified import compare_outputs, verified_drivers

SOURCES = (pages.SOURCE, HERE / "wal_codec.qq")


def replace(raw, offset, value, width=4):
    return raw[:offset] + value.to_bytes(width, "big") + raw[offset + width:]


def damaged(raw, size, schema, rng, rounds):
    count = len(raw) // size
    yield "page count", replace(raw, 28, count + 1)
    yield "free count", replace(raw, 36, count)
    yield "missing cells", replace(raw, 103, 65535, 2)
    yield "orphan", replace(raw + bytes(size), 28, count + 1)
    trunk = int.from_bytes(raw[32:36], "big")
    if trunk:
        yield "free list cycle", replace(raw, (trunk - 1) * size, trunk)
    pointers = []
    for _, name, _, root, _ in schema:
        start = (root - 1) * size
        interior = raw[start] in (2, 5)
        slots = start + (12 if interior else 8)
        n = int.from_bytes(raw[start + 3:start + 5], "big")
        pointers.extend(range(slots, slots + 2 * n, 2))
        if n >= 2:
            first = int.from_bytes(raw[slots:slots + 2], "big")
            yield f"{name} duplicate cell", replace(raw, slots + 2, first, 2)
        if interior:
            yield f"{name} child cycle", replace(raw, start + 8, root)
            yield f"{name} missing child", replace(raw, start + 8, count + 1)
    if any(raw[52:56]):
        # A type 4 pointer map entry names the preceding overflow page.
        links = []
        for page in range(2, count + 1, size // 5 + 1):
            for i in range(min(size // 5, count - page)):
                off = (page - 1) * size + 5 * i
                if raw[off] == 4:
                    links.append(off)
        if not links:
            raise ValueError("expected a multi-page overflow chain")
        off = rng.choice(links)
        parent = int.from_bytes(raw[off + 1:off + 5], "big")
        yield "overflow map", replace(raw, off + 1, 0)
        yield "overflow cycle", replace(raw, (parent - 1) * size, parent)
    for slot in rng.sample(pointers, min(len(pointers), rounds)):
        # An offset in the page header or the final three bytes cannot fit a cell.
        offset = rng.choice((rng.randrange(8), size - rng.randrange(1, 4)))
        yield f"cell at {slot} pointing to {offset}", replace(raw, slot, offset, 2)
    for cut in (0, 99, 100, size, (count - 1) * size, *rng.sample(range(size + 1, (count - 1) * size), rounds)):
        yield f"cut at {cut}", raw[:cut]


def check_pages(repack, folder, size, mode, rng, rounds):
    path = folder / f"pages-{size}.db"
    expected = pages.fixture(path, size, mode, "UTF-8")
    raw = path.read_bytes()
    # SQLite ignores the header page count if the change counter no longer validates it.
    stale = replace(raw, 28, len(raw) // size + 1)
    stale = replace(stale, 92, stale[92] ^ 1, 1)
    path.write_bytes(stale)
    if pages.observe(path) != expected:
        raise ValueError("SQLite did not recompute a stale page count")
    out = repack(stale, f"{size} byte pages, stale page count", 0)
    path.write_bytes(out)
    if pages.observe(path) != expected:
        raise ValueError("repacking changed rows with a stale page count")
    total = 0
    for label, data in damaged(raw, size, expected[1], rng, rounds):
        repack(data, f"{size} byte pages, {label}", 3)
        total += 1
    return total


def check_wal(replay, folder, size, rng, rounds):
    base, raw, marks = wal.fixture(folder / f"wal-{size}.db", size)
    path = folder / "recovery.db"
    width = size + 24
    for i in range(rounds):
        # Cycle through growth, updates, shrink and regrowth. FULL may pad a commit with duplicate frames.
        tx = i % (len(marks) - 1)
        start = 32 + width * rng.randrange(marks[tx], marks[tx + 1])
        expected = wal.checkpoint(path, base, raw[:start])
        pos = start + rng.randrange(width)
        flipped = replace(raw, pos, raw[pos] ^ (1 << rng.randrange(8)), 1)
        for label, log in (("cut", raw[:pos]), ("flip", flipped)):
            # Check both the live view after SQLite rebuilt its index and the standalone image QQ returns.
            got = replay(wal.replay_input(base, log), f"{size} byte pages, WAL {label} at {pos}", 0)
            if got != expected or wal.checkpoint(path, base, log) != expected:
                raise ValueError(f"{size} byte pages, WAL {label} at {pos} crossed a commit boundary")
            if wal.checkpoint(path, got, b"") != got:
                raise ValueError(f"{size} byte pages, WAL {label} at {pos} changed after reopen")
    return 2 * rounds


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", default=str(ROOT / "bin/qq"))
    parser.add_argument("--target", default="native")
    parser.add_argument("--repack", type=Path)
    parser.add_argument("--wal", type=Path)
    parser.add_argument("--expect-sqlite")
    parser.add_argument("--verify-output", action="store_true",
                        help="also verify and run the direct Linux drivers in both build profiles")
    parser.add_argument("--wasmtime", help="add WASI development and release runs to --verify-output")
    parser.add_argument("--seed", type=int, default=3550000)
    parser.add_argument("--rounds", type=int, default=12)
    args = parser.parse_args()
    if not 1 <= args.rounds <= 256:
        parser.error("--rounds must be between 1 and 256")
    if args.expect_sqlite and sqlite3.sqlite_version != args.expect_sqlite:
        parser.error(f"expected SQLite {args.expect_sqlite}, found {sqlite3.sqlite_version}")
    if args.wasmtime is not None and not args.verify_output:
        parser.error("--wasmtime requires --verify-output")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()

        def build(exe, source):
            if exe:
                return exe.resolve()
            out = folder / source.stem
            subprocess.run([args.qq, "build", "--release", "-t", args.target, "-o", out, source],
                           env=settings, check=True, timeout=120)
            return out

        repack = build(args.repack, SOURCES[0])
        codec = build(args.wal, SOURCES[1])
        repack_commands = [(args.target, (repack,))]
        wal_commands = [(args.target, (codec, str(wal.END)))]
        if args.verify_output:
            for _, label, drivers in verified_drivers(args.qq, folder, settings, SOURCES, wasmtime=args.wasmtime):
                repack_commands.append((label, (drivers["repack"],)))
                wal_commands.append((label, (drivers["wal_codec"], str(wal.END))))
        # Standalone drivers keep their original stderr stream. Verified routes must all be quiet.
        repack_case = partial(compare_outputs, repack_commands, check_stderr=args.verify_output)
        replay_case = partial(compare_outputs, wal_commands, check_stderr=args.verify_output)
        rejects = recoveries = 0
        for size, mode in ((512, 2), (4096, 0)):
            page_rng = random.Random(f"pages-{size}-{args.seed}")
            wal_rng = random.Random(f"wal-{size}-{args.seed}")
            rejects += check_pages(repack_case, folder, size, mode, page_rng, args.rounds)
            recoveries += check_wal(replay_case, folder, size, wal_rng, args.rounds)
    report = (f"SQLite {sqlite3.sqlite_version}, seed {args.seed}, {rejects} rejected databases, "
              f"2 stale counts, {recoveries} WAL recoveries")
    print(f"PASS {report}")
    for label, _ in repack_commands[1:]:
        print(f"PASS {label}, {report}")


if __name__ == "__main__":
    main()
