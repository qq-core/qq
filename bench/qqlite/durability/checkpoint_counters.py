"""Exercise checkpoint counters and recovery after interrupted writes."""

from contextlib import closing, ExitStack
import fcntl
import os
import struct


def recovered_index(fixture, progress, check, update, connect):
    with fixture() as (path, writer, _, _, source, log, _):
        writer.execute(update)
        if writer.execute("PRAGMA wal_checkpoint(RESTART)").fetchone() != (0, 1, 1):
            raise ValueError("could not sync the old WAL generation")
        base, old = source.read(), log.read()
        writer.execute(update)
        prefix = os.pread(log.fileno(), 16, 0)
        if len(prefix) != 16 or len(old) <= 32 or prefix[:12] != old[:12] or prefix[12:] == old[12:16]:
            raise ValueError("expected a new WAL checkpoint sequence")

        # Only the sequence reached disk. The checksum still covers the previous header.
        target = path.with_name("restart.db")
        wal = path.with_name("restart.db-wal")
        target.write_bytes(base)
        wal.write_bytes(prefix + old[16:])
        with ExitStack() as files, closing(connect(target)) as peer:
            check(peer, 1)
            index = files.enter_context(path.with_name("restart.db-shm").open("rb"))
            header = index.read(100)
            if len(header) != 100 or header[:48] != header[48:96] or header[12] != 1:
                raise ValueError("expected two matching WAL index headers")
            if any(header[16:20]) or any(header[96:100]) or wal.stat().st_size != len(old):
                raise ValueError("expected a recovered empty index with the old WAL still present")
            result = progress(target, peer, "truncate")
            image = files.enter_context(target.open("rb")).read()
            if result != (0, 0, 0) or image != base or wal.stat().st_size:
                raise ValueError(f"TRUNCATE after a torn WAL restart returned {result}")
            check(peer, 1)
            peer.execute(update)
            check(peer, 2)
        with closing(connect(target)) as reopened:
            check(reopened, 2)
        return "truncate", result, image, 0


def exercise(fixture, progress, check, update, connect):
    events = [recovered_index(fixture, progress, check, update, connect)]
    with fixture() as (path, writer, _, peer, source, log, index):
        writer.execute(update)
        if writer.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone() != (0, 1, 1):
            raise ValueError("expected a completed one-frame backfill")
        # The OFD lock also conflicts with SQLite's POSIX locks in this process.
        def reader_slot(kind):
            record = struct.pack("=hh4xqqi4x", kind, os.SEEK_SET, 124, 1, 0)
            fcntl.fcntl(index, fcntl.F_OFD_SETLK, record)

        def files():
            return tuple(os.pread(f.fileno(), os.fstat(f.fileno()).st_size, 0) for f in (source, log, index))

        before = files()
        reader_slot(fcntl.F_WRLCK)
        try:
            for mode in ("passive", "full"):
                result = progress(path, peer, mode)
                if result != (0, 1, 1) or files() != before:
                    raise ValueError(f"{mode} changed completed backfill or returned {result}")
                events.append((mode, result, before[0], len(before[1])))
        finally:
            reader_slot(fcntl.F_UNLCK)
        check(peer, 1)

    with fixture() as (path, writer, reader, peer, source, log, index):
        writer.execute("PRAGMA synchronous=OFF")
        for _ in range(255):
            writer.execute(update)
        reader.execute("BEGIN")
        check(reader, 255)
        if writer.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone() != (0, 255, 255):
            raise ValueError("expected 255 backfilled frames")
        writer.execute(update)
        reader.rollback()
        old = struct.pack("<I", 255)
        if os.pread(index.fileno(), 4, 96) != old or os.pread(index.fileno(), 4, 128) != old:
            raise ValueError("expected the checkpoint counters to remain at 255")
        # A short write from 255 to 256 can expose zero without changing DONE.
        if os.pwrite(index.fileno(), struct.pack("<I", 256)[:1], 128) != 1:
            raise ValueError("could not model an interrupted attempt write")
        result = progress(path, peer, "truncate")
        if result != (0, 0, 0) or os.fstat(log.fileno()).st_size:
            raise ValueError(f"TRUNCATE after an interrupted attempt write returned {result}")
        check(peer, 256)
        db = os.pread(source.fileno(), os.fstat(source.fileno()).st_size, 0)
        events.append(("truncate", result, db, 0))
    return events
