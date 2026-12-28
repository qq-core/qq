#!/usr/bin/env python3
"""Compare QQ WAL replay and both checksum orders with SQLite recovery."""

import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile

from direct_linux import TARGETS
from qqlite.durability.driver import HERE, ROOT
from qqlite.durability.verified import verified_drivers

END = 0xFFFFFFFF


def fixture(path, size):
    """Keep the only connection open until the complete WAL has been copied."""
    uri = path.as_uri() + ("?psow=0" if size == 512 else "")
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db:
        db.execute(f"PRAGMA page_size={size}")
        if db.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
            raise RuntimeError("SQLite WAL mode unavailable")
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, k TEXT, v BLOB)")
        db.execute("CREATE INDEX ix ON t(k)")
        if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() != (0, 0, 0):
            raise RuntimeError("could not establish the WAL base")
        base = path.read_bytes()
        log = path.with_name(path.name + "-wal")
        marks = [0]
        for statement in (
            f"INSERT INTO t VALUES(1, 'first', zeroblob({4 * size + 73}))",
            f"INSERT INTO t VALUES(2, 'second', zeroblob({3 * size + 27}))",
            "UPDATE t SET k='updated' WHERE id=2",
            "DELETE FROM t WHERE id=1",
            "VACUUM",
            f"INSERT INTO t VALUES(3, 'last', zeroblob({7 * size + 113}))",
        ):
            db.execute(statement)
            frames, tail = divmod(log.stat().st_size - 32, size + 24)
            if tail or frames <= marks[-1]:
                raise ValueError("expected one complete, growing WAL generation")
            marks.append(frames)
        return base, log.read_bytes(), marks


def checkpoint(path, base, wal):
    """Let SQLite rebuild its own index, read the snapshot and checkpoint it."""
    path.write_bytes(base)
    path.with_name(path.name + "-wal").write_bytes(wal)
    with closing(sqlite3.connect(path)) as db:
        result = db.execute("PRAGMA integrity_check").fetchall()
        if result != [("ok",)]:
            raise ValueError(f"SQLite integrity check failed: {result[:3]}")
        if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() != (0, 0, 0):
            raise ValueError("SQLite checkpoint incomplete")
    return path.read_bytes()


def run(exe, mode, data, expected=0):
    proc = subprocess.run([exe, str(mode)], input=data, stdout=subprocess.PIPE, timeout=30)
    if proc.returncode != expected or (expected and proc.stdout):
        raise ValueError(f"{mode} on {len(data)} bytes returned {proc.returncode}, expected {expected}")
    return proc.stdout


def replay_input(base, raw):
    return len(base).to_bytes(4, "big") + base + raw


def replay(exe, base, raw, limit=END):
    return run(exe, limit, replay_input(base, raw))


def uncommitted(exe, path, base, log, size):
    first = 32 + size + 24
    if any(log[36:40]):
        raise ValueError("the first WAL frame must be uncommitted")
    prefixes = (b"", log[:31], log[:32], log[:33], log[:first - 1], log[:first])
    for tail in (size, 73):
        data = base + base[-tail:]
        for prefix in prefixes:
            if checkpoint(path, data, prefix) != data or replay(exe, data, prefix) != data:
                raise ValueError(f"{size} byte pages, {tail} byte base tail, {len(prefix)} byte WAL prefix changed")
        with closing(sqlite3.connect(path)) as db:
            if db.execute("PRAGMA page_count").fetchone() != (len(base) // size,):
                raise ValueError("SQLite exposed pages from the physical tail")
            if db.execute("SELECT id, k, length(v) FROM t").fetchall() != [(2, "updated", 3 * size + 27)]:
                raise ValueError("the physical tail changed the visible row")
        for limit in (0, 1):
            if replay(exe, data, log, limit) != data:
                raise ValueError(f"frame limit {limit} changed the base before a commit")
    stale = base[:92] + bytes([base[92] ^ 1]) + base[93:]
    for prefix in (b"", log[:first]):
        if replay(exe, stale, prefix) != stale:
            raise ValueError("an aligned base with a stale count was refused")
    for incomplete in (base[:-1], stale + base[-73:]):
        for prefix in prefixes:
            run(exe, END, replay_input(incomplete, prefix), expected=3)


def uncommitted_other_size(exe, path, fixtures):
    for size, (base, _, _) in fixtures.items():
        for other, (_, log, _) in fixtures.items():
            if size == other:
                continue
            first = 56 + other
            if any(log[36:40]):
                raise ValueError("the first WAL frame must be uncommitted")
            for cut in (32, 33, first):
                prefix = log[:cut]
                if checkpoint(path, base, prefix) != base or replay(exe, base, prefix) != base:
                    raise ValueError(f"{size} byte base, {other} byte WAL pages, {cut} byte prefix changed")


def exercise(exe, path, size, base, raw, marks):
    width = size + 24
    native, other = ("le", "be") if raw[3] == 0x82 else ("be", "le")
    flipped = run(exe, other, raw)
    if flipped[3] != raw[3] ^ 1 or run(exe, native, flipped) != raw:
        raise ValueError(f"{size} byte pages did not round-trip both checksum orders")
    images = [checkpoint(path, base, raw[:32 + n * width]) for n in marks]
    if images[0] != base or not len(images[-3]) > len(images[-2]) < len(images[-1]):
        raise ValueError("fixture must shrink then regrow")
    uncommitted(exe, path, images[-2], raw, size)
    for log in (raw, flipped):
        for i, mark in enumerate(marks):
            expected = images[i]
            end = 32 + mark * width
            if checkpoint(path, base, log[:end]) != expected or replay(exe, base, log, mark) != expected:
                raise ValueError(f"{size} byte pages at reader frame {mark} disagree")
            if i:
                # FULL sync can pad a sector by repeating the commit frame. Only the first copy commits.
                start = 32 + marks[i - 1] * width
                commit = next(p for p in range(start, end, width) if any(log[p + 4:p + 8])) + width
                if replay(exe, base, log[:commit - 1]) != images[i - 1]:
                    raise ValueError(f"partial commit before frame {mark} became visible")
                if commit < end and replay(exe, base, log[:end - 1]) != expected:
                    raise ValueError("torn sector padding lost a complete commit")
        # A crash can interrupt a checkpoint in the middle of the last base page.
        if replay(exe, base[:-1], log) != images[-1]:
            raise ValueError("WAL did not repair a partial checkpoint")
        # A stale salt, broken checksum or torn payload ends recovery at the preceding commit.
        first = 32 + marks[-2] * width
        for offset in (0, 4, 8, 12, 16, 20, 24, width - 1):
            damaged = bytearray(log)
            damaged[first + offset] ^= 1
            if replay(exe, base, damaged) != images[-2] or checkpoint(path, base, damaged) != images[-2]:
                raise ValueError(f"damaged frame byte {offset} crossed a commit boundary")
        for offset in (0, 4, 8, 12, 16, 20, 24, 28):
            broken = bytearray(log[:32])
            broken[offset] ^= 1
            run(exe, native, broken, expected=3)
        run(exe, native, log[:31], expected=3)
        for partial in (b"", log[:31], log[:32], broken + log[32:]):
            if replay(exe, base, partial) != base or checkpoint(path, base, partial) != base:
                raise ValueError("a damaged or interrupted WAL header changed the base")


def recover_wal(exe, folder, label):
    path = folder / "recovery.db"
    fixtures = {size: fixture(folder / f"{size}.db", size) for size in (512, 4096, 65536)}
    uncommitted_other_size(exe, path, fixtures)
    for size, inputs in fixtures.items():
        exercise(exe, path, size, *inputs)
    print(f"PASS {label}, SQLite {sqlite3.sqlite_version}, 42 snapshots, 36 torn commits, 48 damaged frames, "
          "54 rejected headers, 6 partial checkpoints, 108 no-commit base checks", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", default=str(ROOT / "bin/qq"))
    parser.add_argument("--target", default="native")
    parser.add_argument("--exe", type=Path, help="test a prebuilt driver")
    parser.add_argument("--expect-sqlite", help="require a specific linked SQLite version")
    parser.add_argument("--verify-output", action="store_true", help="also verify both direct Linux build profiles")
    parser.add_argument("--wasmtime", help="also verify both WASI build profiles using this Wasmtime executable")
    args = parser.parse_args()
    if args.expect_sqlite and args.expect_sqlite != sqlite3.sqlite_version:
        raise ValueError(f"expected SQLite {args.expect_sqlite}, found {sqlite3.sqlite_version}")
    targets = TARGETS if args.verify_output else ()
    source = HERE / "wal_codec.qq"
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        exe = args.exe.resolve() if args.exe else folder / "wal_codec"
        if not args.exe:
            subprocess.run([args.qq, "build", "--release", "-t", args.target, "-o", exe, source],
                           env=settings, check=True, timeout=120)
        recover_wal(exe, folder, exe.name if args.exe else args.target)
        if targets or args.wasmtime is not None:
            for work, label, drivers in verified_drivers(args.qq, folder, settings, (source,),
                                                        targets=targets, wasmtime=args.wasmtime):
                recover_wal(drivers["wal_codec"], work, label)


if __name__ == "__main__":
    main()
