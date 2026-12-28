#!/usr/bin/env python3
"""Compare Linux QQ checkpoints with a second SQLite connection and interrupt C11 writes."""

import argparse
from contextlib import closing, contextmanager, ExitStack
from functools import partial
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tempfile

import test_qqlite_durability as wal
from qqlite.durability import checkpoint_counters
from qqlite.durability.driver import HERE, ROOT

VALUE = "SELECT value FROM t WHERE id=1"
UPDATE = "UPDATE t SET value=value+1 WHERE id=1"


def invoke(exe, path, mode, fault=None, spec=None, code=0):
    settings = dict(os.environ, LD_PRELOAD=str(fault), QQLITE_FAULT=spec) if fault else None
    run = subprocess.run([exe, path, mode], env=settings, stdout=subprocess.PIPE, timeout=20)
    if run.returncode not in ((code,) if isinstance(code, int) else code) or (run.returncode and run.stdout):
        raise ValueError(f"{mode} {spec} returned {run.returncode} and {run.stdout[:64]!r}, expected {code}")
    if not run.returncode:
        return tuple(map(int, run.stdout.split()))


def check(db, expected):
    row = db.execute(VALUE).fetchone()
    if row != (expected,) or db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError(f"expected a consistent database with value {expected}, got {row}")


def connection(path):
    db = sqlite3.connect(path, isolation_level=None, timeout=0)
    db.execute("PRAGMA wal_autocheckpoint=0")
    db.execute("PRAGMA synchronous=FULL")
    return db


@contextmanager
def live(folder, size=512):
    with tempfile.TemporaryDirectory(dir=folder) as tmp, ExitStack() as files, ExitStack() as stack:
        path = Path(tmp) / "test.db"
        writer = stack.enter_context(closing(connection(path)))
        writer.execute(f"PRAGMA page_size={size}")
        if writer.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
            raise ValueError("WAL unavailable")
        writer.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, value)")
        writer.execute("INSERT INTO t VALUES(1,0)")
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        reader = stack.enter_context(closing(connection(path)))
        peer = stack.enter_context(closing(connection(path)))
        # Closing any descriptor for the database or index can drop this process's SQLite locks.
        # Inspect both through one set of descriptors kept open until all clients exit.
        source, log, index = (files.enter_context(open(str(path) + suffix, "r+b", buffering=0))
                              for suffix in ("", "-wal", "-shm"))
        yield path, writer, reader, peer, source, log, index


def contents(file):
    return os.pread(file.fileno(), os.fstat(file.fileno()).st_size, 0)


def pin(db, value):
    db.execute("BEGIN")
    check(db, value)


def progress(exe, path, peer, mode):
    if exe:
        return invoke(exe, path, mode)
    return peer.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()


def scenario(exe, folder, size):
    events = []
    with live(folder, size) as (path, writer, reader, peer, source, log, index):
        def step(mode):
            result = progress(exe, path, peer, mode)
            header = os.pread(index.fileno(), 136, 0)
            if len(header) != 136 or header[:48] != header[48:96]:
                raise ValueError("inconsistent index headers after checkpoint")
            frames = struct.unpack_from("<I", header, 16)[0]
            done = struct.unpack_from("<I", header, 96)[0]
            if (frames, done) != result[1:] or done > frames:
                raise ValueError(f"{mode} returned {result} with {frames} frames and {done} backfilled")
            events.append((mode, result, contents(source), os.fstat(log.fileno()).st_size))

        pin(reader, 0)
        writer.execute(UPDATE)
        step("passive")
        step("full")
        check(reader, 0)
        reader.rollback()
        pin(reader, 1)
        writer.execute(UPDATE)
        step("passive")
        step("full")
        check(reader, 1)
        reader.rollback()
        writer.execute("BEGIN IMMEDIATE")
        writer.execute(UPDATE)
        step("full")
        check(peer, 2)
        writer.rollback()
        writer.execute(UPDATE)
        writer.execute("BEGIN IMMEDIATE")
        step("passive")
        writer.rollback()
        writer.execute(UPDATE)
        pin(reader, 4)
        for mode in ("full", "restart", "truncate"):
            step(mode)
        check(reader, 4)
        reader.rollback()
        before = contents(log)
        salt = os.pread(index.fileno(), 8, 32)
        step("restart")
        if contents(log) != before or os.pread(index.fileno(), 8, 32) != salt:
            raise ValueError("RESTART replaced the active generation")
        step("truncate")
        after = os.pread(index.fileno(), 136, 0)
        if int.from_bytes(after[32:36], "big") != (int.from_bytes(salt[:4], "big") + 1) & 0xFFFFFFFF:
            raise ValueError("TRUNCATE did not advance the generation")
        if struct.unpack_from("<5I", after, 100) != (0, 0, wal.END, wal.END, wal.END) or any(after[128:132]):
            raise ValueError("TRUNCATE left stale marks")
        writer.execute(UPDATE)
        check(peer, 5)
        step("full")
        check(reader, 5)
    return events


def shrink(exe, folder):
    events = []
    with live(folder) as (path, writer, reader, peer, source, log, index):
        writer.execute("INSERT INTO t VALUES(2,zeroblob(18000))")
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        writer.execute("DELETE FROM t WHERE id=2")
        writer.execute("VACUUM")
        pin(reader, 0)
        writer.execute("INSERT INTO t VALUES(3,zeroblob(4000))")
        for mode in ("passive", "full"):
            result = progress(exe, path, peer, mode)
            events.append((mode, result, contents(source)))
            if mode == "passive":
                if reader.execute("SELECT count(*) FROM t").fetchone() != (1,):
                    raise ValueError("checkpoint changed an existing snapshot")
                reader.rollback()
        check(peer, 0)
    return events


def spill(exe, folder):
    # Occupy all four reader slots, then spill a transaction beyond the pinned prefix.
    events = []
    with live(folder) as (path, writer, reader, peer, source, log, index), ExitStack() as stack:
        writer.execute("PRAGMA cache_size=4")
        writer.execute("PRAGMA cache_spill=1")
        readers = [reader] + [stack.enter_context(closing(connection(path))) for _ in range(3)]
        for value, handle in enumerate(readers, 1):
            writer.execute(UPDATE)
            pin(handle, value)
        writer.execute(UPDATE)
        before = contents(index)
        marks = struct.unpack_from("<4I", before, 104)
        if len(set(marks)) != 4 or wal.END in marks:
            raise ValueError(f"expected four distinct reader marks, got {marks}")
        frames = struct.unpack_from("<I", before, 16)[0]
        writer.execute("BEGIN IMMEDIATE")
        writer.execute(UPDATE)
        writer.execute("INSERT INTO t VALUES(2,zeroblob(50000))")
        if os.fstat(log.fileno()).st_size <= 32 + frames * (512 + 24) or os.pread(index.fileno(), 96, 0) != before[:96]:
            raise ValueError("writer did not spill unpublished frames")
        for value, handle in enumerate(readers, 1):
            mode = "passive" if value % 2 else "full"
            result = progress(exe, path, peer, mode)
            events.append((mode, result, contents(source)))
            check(handle, value)
            check(peer, 5)
            if peer.execute("SELECT count(*) FROM t").fetchone() != (1,):
                raise ValueError("uncommitted insert became visible")
            handle.rollback()
        writer.rollback()
        result = progress(exe, path, peer, "full")
        events.append(("full", result, contents(source)))
        writer.execute(UPDATE)
        check(peer, 6)
    return events


def compare(exe, folder, run, *args):
    expected = run(None, folder, *args)
    actual = run(exe, folder, *args)
    for i, (ref, got) in enumerate(zip(expected, actual, strict=True)):
        if ref != got:
            detail = ""
            if ref[2] != got[2]:
                changed = next((k for k, pair in enumerate(zip(ref[2], got[2])) if pair[0] != pair[1]),
                               min(len(ref[2]), len(got[2])))
                detail = f", main differs at byte {changed}, lengths {len(ref[2])} and {len(got[2])}"
            if ref[3:] != got[3:]:
                detail += f", WAL lengths {ref[3]} and {got[3]}"
            raise ValueError(f"{run.__name__}{args} step {i}, SQLite {ref[:2]}, {exe.name} {got[:2]}{detail}")
    return len(expected)


def counters(exe, folder):
    reject = partial(invoke, exe, code=3) if exe else None
    return checkpoint_counters.exercise(
        partial(live, folder), partial(progress, exe), check, UPDATE, connection, reject)


def offline(exe, folder, size):
    base, raw, _ = wal.fixture(folder / f"src-{size}.db", size)
    path = folder / "offline.db"
    log, index = (Path(str(path) + suffix) for suffix in ("-wal", "-shm"))
    # A power loss can persist dirty sectors out of order after syncing
    # the WAL. Mix old and new sectors and tear one in the middle.
    target = wal.checkpoint(folder / "reference.db", base, raw)
    mixed = bytearray(base.ljust(len(target), b"\0"))
    for offset in range(0, len(target), 1024):
        n = 237 if offset == 0 else 512
        mixed[offset:offset + n] = target[offset:offset + n]
    if mixed == target or mixed == base:
        raise ValueError("fixture needs a partially persisted database")
    cases = ((base, raw), (base[:-1], raw), (mixed, raw), (base, raw[:-1]))
    for i, (image, data) in enumerate(cases):
        expected = wal.checkpoint(folder / "reference.db", base, data)
        path.write_bytes(image)
        log.write_bytes(data)
        if i:
            index.write_bytes(b"stale".ljust(32768, b"\xff"))
        if invoke(exe, path, "truncate") != (0, 0, 0) or log.stat().st_size:
            raise ValueError("incomplete offline checkpoint")
        if path.read_bytes() != expected:
            raise ValueError(f"offline recovery disagrees at {size} case {i}")
        with closing(sqlite3.connect(path)) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("damaged database after offline checkpoint")
    # No commit can repair these missing bytes. Neither file may change on refusal.
    for invalid, prefix in ((base[:-size], raw[:32]), (base[:-1], raw[:32])):
        path.write_bytes(invalid)
        log.write_bytes(prefix)
        invoke(exe, path, "truncate", code=3)
        if path.read_bytes() != invalid or log.read_bytes() != prefix:
            raise ValueError("a rejected recovery changed the database or WAL")
    return len(cases)



def empty_wal(exe, folder):
    with live(folder) as (path, writer, _, _, source, wal_file, _):
        writer.execute(UPDATE)
        if writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() != (0, 0, 0):
            raise ValueError("could not establish the WAL base")
        base = contents(source)
        writer.execute(UPDATE)
        header = os.pread(wal_file.fileno(), 32, 0)
        if len(header) != 32:
            raise ValueError("could not establish a complete WAL header")
    _, other, _ = wal.fixture(folder / "other-size.db", 4096)
    uncommitted = other[:56 + 4096]
    if len(uncommitted) != 56 + 4096 or any(uncommitted[36:40]):
        raise ValueError("expected a complete uncommitted frame")
    bad_magic = bytes([header[0] ^ 1]) + header[1:]
    bad_checksum = header[:-1] + bytes([header[-1] ^ 1])
    prefixes = (None, b"", header[:1], header[:31], header, bad_magic + b"\0", bad_checksum + b"\0",
                other[:32], uncommitted)
    path = folder / "physical-tail.db"
    log = Path(str(path) + "-wal")
    index = Path(str(path) + "-shm")
    total = 0
    for suffix in (base[-512:], base[-73:]):
        for log_data in prefixes:
            for mode in ("passive", "full", "restart", "truncate"):
                index.unlink(missing_ok=True)
                raw = base + suffix
                path.write_bytes(raw)
                if log_data is None:
                    log.unlink(missing_ok=True)
                else:
                    log.write_bytes(log_data)
                if invoke(exe, path, mode) != (0, 0, 0) or path.read_bytes() != raw:
                    raise ValueError("empty checkpoint changed the logical database")
                expected = b"" if log_data is not None and mode == "truncate" else log_data
                actual = log.read_bytes() if log.exists() else None
                if actual != expected:
                    raise ValueError("empty checkpoint changed the WAL unexpectedly")
                if log_data is not None and actual != log_data:
                    log.write_bytes(log_data)
                with closing(connection(path)) as reference:
                    if reference.execute(f"PRAGMA wal_checkpoint({mode})").fetchone() != (0, 0, 0):
                        raise ValueError("SQLite failed to checkpoint its empty WAL")
                    if path.read_bytes() != raw:
                        raise ValueError("SQLite unexpectedly changed the database")
                    if log_data is not None and log.read_bytes() != expected:
                        raise ValueError("SQLite unexpectedly changed the WAL")
                    if reference.execute("PRAGMA page_count").fetchone() != (len(base) // 512,):
                        raise ValueError("SQLite exposed pages from the physical tail")
                    check(reference, 1)
                total += 1
    stale = base[:92] + bytes([base[92] ^ 1]) + base[93:]
    for invalid in (base[:-1], stale + base[-73:]):
        for prefix in (None, header[:31]):
            path.write_bytes(invalid)
            if prefix is None:
                log.unlink(missing_ok=True)
            else:
                log.write_bytes(prefix)
            invoke(exe, path, "truncate", code=3)
            if (log.read_bytes() if log.exists() else None) != prefix or path.read_bytes() != invalid:
                raise ValueError("empty checkpoint modified an incomplete page")
            total += 1
    # A recognized header with an unsupported version must not be discarded.
    future = bytearray(header + b"\0")
    struct.pack_into(">I", future, 4, 3007001)
    a = b = 0
    for x, y in struct.iter_unpack(">II" if future[3] & 1 else "<II", future[:24]):
        a = (a + x + b) & wal.END
        b = (b + y + a) & wal.END
    struct.pack_into(">II", future, 24, a, b)
    path.write_bytes(base)
    log.write_bytes(future)
    invoke(exe, path, "truncate", code=6)
    if path.read_bytes() != base or log.read_bytes() != future:
        raise ValueError("checkpoint changed an unsupported WAL format")
    with closing(sqlite3.connect(path)) as reference:
        try:
            reference.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.OperationalError as err:
            if err.sqlite_errorcode != sqlite3.SQLITE_CANTOPEN:
                raise
        else:
            raise ValueError("SQLite accepted an unsupported WAL format")
        if path.read_bytes() != base or log.read_bytes() != future:
            raise ValueError("SQLite changed an unsupported WAL format")
    return total + 1


def collision(exe, folder):
    import fcntl

    with live(folder) as (path, writer, reader, peer, source, log, index):
        writer.execute(UPDATE)
        before = tuple(map(contents, (source, log, index)))
        fcntl.lockf(index, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 121)
        try:
            for mode in ("passive", "full", "restart", "truncate"):
                if invoke(exe, path, mode) != (1, -1, -1):
                    raise ValueError(f"{mode} ignored the active checkpointer")
        finally:
            fcntl.lockf(index, fcntl.LOCK_UN, 1, 121)
        if before != tuple(map(contents, (source, log, index))):
            raise ValueError("a blocked checkpointer changed the files")
        check(peer, 1)


def restarting(exe, folder):
    # SQLite publishes both mxFrame=0 headers before clearing the previous
    # generation's backfill count. Hold the real writer slot across this window.
    with live(folder) as (path, writer, reader, peer, source, log, index):
        writer.execute("BEGIN IMMEDIATE")
        old = contents(index)
        if struct.unpack_from("<I", old, 16)[0] or struct.unpack_from("<I", old, 96)[0]:
            raise ValueError("expected an empty generation")
        try:
            os.pwrite(index.fileno(), struct.pack("<I", 1), 96)
            os.pwrite(index.fileno(), struct.pack("<I", 1), 128)
            before = tuple(map(contents, (source, log, index)))
            for mode in ("passive", "full", "restart", "truncate"):
                if invoke(exe, path, mode) != (1, -1, -1):
                    raise ValueError(f"{mode} raced with a pending WAL restart")
            if before != tuple(map(contents, (source, log, index))):
                raise ValueError("checkpoint changed a pending restart")
        finally:
            os.pwrite(index.fileno(), old[96:100], 96)
            os.pwrite(index.fileno(), old[128:132], 128)
            writer.rollback()
        writer.execute(UPDATE)
        check(peer, 1)


def false_progress(exe, folder):
    # Both counters can agree while the last update is still only in the WAL.
    # Losing this leaf leaves a structurally valid database with an old value.
    with live(folder) as (path, writer, reader, peer, source, log, index):
        writer.execute(UPDATE)
        check(peer, 1)
        original = contents(index)
        frames = original[16:20]
        if frames == bytes(4) or any(original[96:100]):
            raise ValueError("expected uncheckpointed frames")
        try:
            os.pwrite(index.fileno(), frames, 96)
            os.pwrite(index.fileno(), frames, 128)
            before = tuple(map(contents, (source, log, index)))
            invoke(exe, path, "truncate", code=3)
            if before != tuple(map(contents, (source, log, index))):
                raise ValueError("a false backfill count discarded a committed update")
        finally:
            os.pwrite(index.fileno(), original[96:100], 96)
            os.pwrite(index.fileno(), original[128:132], 128)
        if invoke(exe, path, "truncate") != (0, 0, 0):
            raise ValueError("could not retry after restoring the index")
        with closing(connection(path)) as reopened:
            check(reopened, 1)


def publishing(exe, folder, fault, action):
    # Interrupt every positional write, including each half of index publication.
    # Keep another SQLite handle alive so a cold reopen cannot hide a broken index.
    for number in range(1, 32):
        with live(folder) as (path, writer, reader, peer, source, log, index):
            writer.execute(UPDATE)
            result = invoke(exe, path, "truncate", fault, f"pwrite:{number}:{action}", (0, 86))
            check(peer, 1)
            writer.execute(UPDATE)
            check(reader, 2)
            if peer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() != (0, 0, 0):
                raise ValueError(f"checkpoint could not resume after positional write {number}")
            check(peer, 2)
            if result is not None:
                if number < 5 or result != (0, 0, 0):
                    raise ValueError("live injection missed database or index writes")
                return number - 1
    raise ValueError("too many writes in one-page checkpoint")


def interrupts(exe, folder, fault):
    # Interrupt the first database page, sync boundaries and final WAL truncation.
    base, raw, _ = wal.fixture(folder / "source.db", 512)
    expected = wal.checkpoint(folder / "committed.db", base, raw)
    path = folder / "interrupted.db"
    log = Path(str(path) + "-wal")
    count = 0
    for op in ("pwrite:1", "fsync:1", "fsync:2", "fsync:3", "ftruncate:1", "ftruncate:2"):
        cases = [("kill", 86), ("fail", 5)]
        if op.startswith("pwrite"):
            cases.extend([("short", 0), ("tear", 86)])
        for action, code in cases:
            path.write_bytes(base)
            log.write_bytes(raw)
            invoke(exe, path, "truncate", fault, f"{op}:{action}", code)
            if wal.checkpoint(folder / "retry.db", path.read_bytes(), log.read_bytes()) != expected:
                raise ValueError(f"incomplete recovery after {op}:{action}")
            count += 1
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", default=str(ROOT / "bin/qq"))
    parser.add_argument("--target", default="native")
    parser.add_argument("--expect-sqlite")
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--faults", action="store_true", help="inject syscall failures in the C11 driver")
    parser.add_argument("--cc", default="cc")
    args = parser.parse_args()
    if sys.platform != "linux" or sys.maxsize < 2**63 - 1:
        print("SKIP requires 64-bit Linux OFD locks")
        return
    if args.expect_sqlite and args.expect_sqlite != sqlite3.sqlite_version:
        parser.error(f"expected SQLite {args.expect_sqlite}, found {sqlite3.sqlite_version}")
    if args.faults and args.target != "native":
        parser.error("faults require the native C11 backend")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        exe = args.exe.resolve() if args.exe else folder / "checkpoint"
        if not args.exe:
            subprocess.run([args.qq, "build", "--release", "-t", args.target, "-o", exe, HERE / "checkpoint.qq"],
                           env=dict(os.environ, QQ_STD=str(ROOT / "std")), check=True, timeout=120)
        collision(exe, folder)
        restarting(exe, folder)
        false_progress(exe, folder)
        total = 10 + compare(exe, folder, shrink) + compare(exe, folder, spill)
        total += compare(exe, folder, counters)
        recovered = empty_wal(exe, folder)
        for size in (512, 4096, 65536):
            total += compare(exe, folder, scenario, size)
            recovered += offline(exe, folder, size)
        faults = 0
        if args.faults:
            fault = folder / "fault.so"
            subprocess.run([args.cc, "-std=c11", "-shared", "-fPIC", "-O2", HERE / "fault.c", "-o", fault],
                           check=True, timeout=60)
            faults = interrupts(exe, folder, fault)
            for action in ("kill", "tear"):
                faults += publishing(exe, folder, fault, action)
        print(f"PASS {exe.name}, SQLite {sqlite3.sqlite_version}, {total} live checks, "
              f"{recovered} offline, {faults} faults")


if __name__ == "__main__":
    main()
