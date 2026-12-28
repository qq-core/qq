"""Check durability boundaries before SQLite can finish an interrupted checkpoint."""

from contextlib import ExitStack
import os
from pathlib import Path

import test_qqlite_durability as wal
from . import checkpoint_counters


def boundaries(path, base, raw, expected):
    # Check the target descriptor as well as both images. Syncing the wrong
    # file can leave the correct bytes in the kernel cache.
    log = Path(str(path) + "-wal")
    return {"fsync:1": (log, base, raw),
            "fsync:2": (path, expected, raw),
            "ftruncate:2": (log, expected, raw),
            "fsync:3": (log, expected, b"")}


def offline(probe, folder):
    # Interrupt the first database page, sync boundaries and final WAL truncation.
    base, raw, _ = wal.fixture(folder / "source.db", 512)
    expected = wal.checkpoint(folder / "committed.db", base, raw)
    path = folder / "interrupted.db"
    log = Path(str(path) + "-wal")
    points = boundaries(path, base, raw, expected)
    count = 0
    for op in ("pwrite:1", "ftruncate:1", *points):
        cases = [("kill", 86), ("fail", 5)]
        if op.startswith("pwrite"):
            cases.extend([("short", 0), ("tear", 86)])
        for action, code in cases:
            path.write_bytes(base)
            log.write_bytes(raw)
            target = points[op][0] if op in points else path
            probe(path, spec=f"{op}:{action}", code=code, target=target)
            images = path.read_bytes(), log.read_bytes()
            if op in points and images != points[op][1:]:
                raise ValueError(f"wrong offline images at {op}:{action}")
            if wal.checkpoint(folder / "retry.db", *images) != expected:
                raise ValueError(f"incomplete recovery after {op}:{action}")
            count += 1
    return count


def live(probe, fixture, update, check, contents):
    count = 0
    for op in ("fsync:1", "fsync:2", "ftruncate:2", "fsync:3"):
        for action, code in (("kill", 86), ("fail", 5)):
            with fixture(shrink=True) as (path, writer, _, peer, source, log, index):
                # NORMAL can leave both pages of this transaction unsynced.
                writer.execute("PRAGMA synchronous=NORMAL")
                writer.execute("BEGIN")
                writer.execute("PRAGMA user_version=37")
                writer.execute(update)
                writer.commit()
                base, raw = contents(source), contents(log)
                header = os.pread(index.fileno(), 100, 0)
                expected = wal.checkpoint(path.with_name("expected.db"), base, raw)
                if len(base) <= len(expected) or base[:512] == expected[:512] or base[512:1024] == expected[512:1024]:
                    raise ValueError("expected a shrink and changes on both surviving pages")
                target, image, remaining = boundaries(path, base, raw, expected)[op]
                probe(path, spec=f"{op}:{action}", code=code, target=target)
                if contents(source) != image or contents(log) != remaining:
                    raise ValueError(f"wrong live images at {op}:{action}")
                after = os.pread(index.fileno(), 100, 0)
                if op in ("fsync:1", "fsync:2"):
                    if after != header:
                        raise ValueError(f"published progress before database sync at {op}:{action}")
                elif len(after) != 100 or after[:48] != after[48:96] or any(after[16:20] + after[96:]):
                    raise ValueError(f"index reset incomplete at {op}:{action}")
                check(peer, 1)
                if peer.execute("PRAGMA user_version").fetchone() != (37,):
                    raise ValueError(f"missing page one after {op}:{action}")
                count += 1

    # Another checkpointer can publish DONE without syncing the database.
    # Retiring its WAL must still wait for a successful database sync.
    with fixture() as (path, writer, _, peer, source, log, index):
        writer.execute(update)
        writer.execute("PRAGMA synchronous=OFF")
        if writer.execute("PRAGMA wal_checkpoint(FULL)").fetchone() != (0, 1, 1):
            raise ValueError("expected a completed backfill")
        before = contents(source), contents(log), os.pread(index.fileno(), 100, 0)
        probe(path, spec="fsync:1:fail", code=5, target=path)
        if before != (contents(source), contents(log), os.pread(index.fileno(), 100, 0)):
            raise ValueError("retired a completed backfill after database sync failed")
        if peer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() != (0, 0, 0):
            raise ValueError("could not retry a completed backfill")
        check(peer, 1)
    return count + 1


def retire_empty(probe, fixture, update, check, connect, contents):
    # The first sync attempt leaves a zero-length WAL that still needs syncing.
    stops = (("ftruncate:1:fail", 5, False), ("fsync:1:kill", 86, True), ("fsync:1:fail", 5, True))
    with ExitStack() as files:
        def retry(path, peer, mode):
            wal_path = Path(str(path) + "-wal")
            # Keep the descriptors open until the SQLite connections are closed.
            opened = [files.enter_context(p.open("rb")) for p in (path, wal_path, Path(str(path) + "-shm"))]
            peer.execute("BEGIN")
            check(peer, 1)
            base, raw, index = map(contents, opened)
            for spec, code, empty in stops:
                probe(path, mode=mode, spec=spec, code=code, target=wal_path)
                if tuple(map(contents, opened)) != (base, b"" if empty else raw, index):
                    raise ValueError(f"empty-index WAL retirement changed unexpected bytes at {spec}")
                check(peer, 1)
            result = probe(path, mode=mode, fault=None)
            if tuple(map(contents, opened)) != (base, b"", index):
                raise ValueError("empty-index WAL retirement retry changed the database or index")
            check(peer, 1)
            peer.rollback()
            return result

        checkpoint_counters.recovered_index(fixture, retry, check, update, connect)
    return len(stops)


def finish_restart(probe, fixture, update, check, contents):
    # Keep the retained commit until the database is synced and both counters are cleared.
    stops = ("fsync:1:fail", "pwrite:6:kill", "ftruncate:1:fail", "fsync:2:kill")
    for spec in stops:
        with checkpoint_counters.restarted_fixture(fixture, update, check, contents) as state:
            path, _, reader, _, files, _, finished = state
            base, wal, pending = map(contents, files)
            log, index = (Path(file.name) for file in files[1:])
            # The sixth write clears ATTEMPT after the reader marks and DONE.
            tried = finished[:128] + pending[128:132] + finished[132:]
            points = {"fsync:1:fail": (path, 5, wal, pending),
                      "pwrite:6:kill": (index, 86, wal, tried),
                      "ftruncate:1:fail": (log, 5, wal, finished),
                      "fsync:2:kill": (log, 86, b"", finished)}
            target, code, raw, header = points[spec]
            probe(path, spec=spec, code=code, target=target)
            if tuple(map(contents, files)) != (base, raw, header):
                raise ValueError(f"restart retry left unexpected files at {spec}")
            check(reader, 257)
            if probe(path, fault=None) != (0, 0, 0) or tuple(map(contents, files)) != (base, b"", finished):
                raise ValueError(f"could not finish the interrupted restart after {spec}")
            check(reader, 257)
    return len(stops)


def publishing(probe, fixture, update, check, action):
    # Interrupt every positional write, including each half of index publication.
    # Keep another SQLite handle alive so a cold reopen cannot hide a broken index.
    for number in range(1, 32):
        with fixture() as (path, writer, reader, peer, *_):
            writer.execute(update)
            result = probe(path, spec=f"pwrite:{number}:{action}", code=(0, 86))
            check(peer, 1)
            writer.execute(update)
            check(reader, 2)
            if peer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() != (0, 0, 0):
                raise ValueError(f"checkpoint could not resume after positional write {number}")
            check(peer, 2)
            if result is not None:
                if number < 5 or result != (0, 0, 0):
                    raise ValueError("live injection missed database or index writes")
                return number - 1
    raise ValueError("too many writes in one-page checkpoint")
