"""Exercise checkpoint counters and recovery after interrupted writes."""

from contextlib import closing, contextmanager, ExitStack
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


def interrupted_reset(fixture, progress, check, update, probe):
    with fixture() as (path, writer, reader, peer, source, log, index):
        writer.execute("PRAGMA synchronous=NORMAL")
        writer.executemany(update, [()] * 257)
        if writer.execute("PRAGMA wal_checkpoint(FULL)").fetchone() != (0, 257, 257):
            raise ValueError("expected a completed backfill at frame 257")
        header = os.pread(index.fileno(), 96, 0)
        if header[:48] != header[48:] or header[16:20] != struct.pack("<I", 257):
            raise ValueError("expected identical published WAL headers")
        if probe:
            # A prefix write cannot leave the low byte set and clear the next one.
            if os.pwrite(index.fileno(), b"\0", 65) != 1:
                raise ValueError("could not model a conflicting frame count")
            if progress(path, peer, "truncate") != (1, -1, -1):
                raise ValueError("treated conflicting WAL headers as a partial reset")
            if os.pwrite(index.fileno(), header[65:66], 65) != 1:
                raise ValueError("could not restore the second header")
        # TRUNCATE writes the second copy first. A stop after byte 17
        # changes its little-endian frame count from 257 to 256.
        if os.pwrite(index.fileno(), header[:16] + b"\0", 48) != 17:
            raise ValueError("could not model a short WAL header reset")
        image = source.read()
        source.seek(0)
        result = progress(path, peer, "truncate")
        if result != (0, 0, 0) or os.fstat(log.fileno()).st_size or source.read() != image:
            raise ValueError(f"TRUNCATE after a partial frame count reset returned {result}")
        check(peer, 257)
        writer.execute(update)
        check(reader, 258)
        return "truncate", result, image, 0


def interrupted_done(fixture, progress, check, update, connect, pinned, reject):
    with fixture() as (path, writer, reader, peer, source, log, index):
        writer.execute("PRAGMA synchronous=OFF")
        writer.execute("BEGIN")
        writer.execute("PRAGMA user_version=37")
        writer.execute(update)
        writer.execute("COMMIT")
        headers = [struct.unpack(">II", os.pread(log.fileno(), 8, 32 + i * 536)) for i in range(2)]
        if headers != [(1, 0), (2, 2)]:
            raise ValueError("expected a non-commit frame with a surviving page")
        for _ in range(253):
            writer.execute(update)
        reader.execute("BEGIN")
        check(reader, 254)
        if writer.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone() != (0, 255, 255):
            raise ValueError("expected a completed backfill at frame 255")
        old = os.pread(index.fileno(), 4, 96)
        if old != struct.pack("<I", 255):
            raise ValueError("expected the old DONE counter")
        writer.execute(update)
        writer.execute(update)
        check(reader, 254)
        reader.rollback()
        if pinned:
            reader.execute("BEGIN")
            check(reader, 256)
            writer.execute(update)
        frames = 258 if pinned else 257
        if writer.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone() != (0, frames, 257):
            raise ValueError("expected a second backfill through frame 257")
        if os.pread(index.fileno(), 4, 96) != struct.pack("<I", 257):
            raise ValueError("expected the new DONE counter")
        # Restoring the upper bytes models a stop after writing one byte.
        if os.pwrite(index.fileno(), old[1:], 97) != 3 or os.pread(index.fileno(), 4, 96) != b"\x01\x00\x00\x00":
            raise ValueError("expected the interrupted counter to name the first frame")

        def files():
            return tuple(os.pread(f.fileno(), os.fstat(f.fileno()).st_size, 0) for f in (source, log))

        def counters():
            return tuple(os.pread(index.fileno(), 4, counter) for counter in (96, 128))

        image, wal = files()
        if image[:512] != wal[56:568]:
            raise ValueError("expected the page from the non-commit frame in the database")
        mode = "passive" if pinned else "truncate"
        if reject:
            version = image[60:64]
            if version != struct.pack(">I", 37) or os.pwrite(source.fileno(), bytes(4), 60) != 4:
                raise ValueError("could not replace the version on the page claimed as backfilled")
            before = files(), counters()
            reject(path, mode)
            if (files(), counters()) != before:
                raise ValueError("rejected checkpoint changed the files or counters")
            if os.pwrite(source.fileno(), version, 60) != 4:
                raise ValueError("could not restore the checkpoint image")
        result = progress(path, peer, mode)
        expected = (0, frames, 257) if pinned else (0, 0, 0)
        after, kept = files()
        if result != expected or image != after:
            raise ValueError(f"{mode} could not resume the interrupted backfill: {result}")
        if counters() != (struct.pack("<I", expected[2]),) * 2:
            raise ValueError(f"{mode} returned the expected count without publishing it")
        if kept != (wal if pinned else b""):
            raise ValueError(f"{mode} left unexpected WAL bytes after retry")
        if pinned:
            check(reader, 256)
            reader.rollback()
        check(peer, frames - 1)
        if peer.execute("PRAGMA user_version").fetchone() != (37,):
            raise ValueError("checkpoint lost the first frame")
        peer.execute(update)
        with closing(connect(path)) as reopened:
            check(reopened, frames)
        return mode, result, after, len(kept)


def exercise(fixture, progress, check, update, connect, reject):
    events = [recovered_index(fixture, progress, check, update, connect),
              interrupted_reset(fixture, progress, check, update, reject is not None)]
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

        # Model SQLITE_FCNTL_CHUNK_SIZE. Only page two is in the WAL, so the
        # main header must account for the unused space after the last page.
        os.ftruncate(source.fileno(), 65536)
        image, wal, _ = files()
        if image[28:32] != struct.pack(">I", 2) or wal[32:36] != struct.pack(">I", 2):
            raise ValueError("expected a two-page database with only its last page logged")
        if reject:
            stale = bytes([image[92] ^ 1])
            if os.pwrite(source.fileno(), stale, 92) != 1:
                raise ValueError("could not invalidate the page count")
            changed = files()
            reject(path, "truncate")
            if files() != changed or os.pwrite(source.fileno(), image[92:93], 92) != 1:
                raise ValueError("checkpoint with a stale page count changed the files")
        for mode, retry in (("restart", False), ("truncate", False), ("truncate", True)):
            # The old WAL can survive a stop after the empty index is published.
            if retry and os.pwrite(log.fileno(), wal, 0) != len(wal):
                raise ValueError("could not restore the previous WAL")
            result = progress(path, peer, mode)
            main, kept, _ = files()
            if main != image or kept != (wal if mode == "restart" else b""):
                raise ValueError(f"{mode} changed the allocated image or left unexpected WAL bytes")
            events.append((mode, result, main, len(kept)))
            check(peer, 1)
        writer.execute(update)
        check(peer, 2)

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
    events.append(interrupted_publication(fixture, progress, check, update, reject is not None))
    for pinned in (False, True):
        events.append(interrupted_done(fixture, progress, check, update, connect, pinned, reject))
    return events


def interrupted_publication(fixture, progress, check, update, probe):
    with fixture() as (path, writer, reader, peer, source, log, index):
        writer.execute(update)
        if writer.execute("PRAGMA wal_checkpoint(FULL)").fetchone() != (0, 1, 1):
            raise ValueError("expected one backfilled frame")
        image, wal = source.read(), log.read()
        suffix = os.pread(index.fileno(), 12, 36)
        if writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() != (0, 0, 0):
            raise ValueError("could not prepare the next WAL generation")
        # Stop the first copy after its new frame count and first salt.
        # Only the second copy has both new salts and a matching checksum.
        header = os.pread(index.fileno(), 48, 48)
        if len(wal) <= 32 or len(header) != 48 or header[36:] == suffix:
            raise ValueError("expected a new index header and a nonempty old WAL")
        if os.pwrite(log.fileno(), wal, 0) != len(wal) or os.pwrite(index.fileno(), suffix, 36) != 12:
            raise ValueError("could not restore the interrupted reset")
        result = progress(path, peer, "truncate")
        source.seek(0)
        if result != (0, 0, 0) or os.fstat(log.fileno()).st_size or source.read() != image:
            raise ValueError(f"TRUNCATE after a partial first header returned {result}")
        if probe and os.pread(index.fileno(), 96, 0) != header * 2:
            raise ValueError("retry replaced the only intact WAL index header")
        check(peer, 1)
        writer.execute(update)
        check(reader, 2)
        return "truncate", result, image, 0


def _put(file, data, offset=0):
    if os.pwrite(file.fileno(), data, offset) != len(data):
        raise ValueError("could not restore interrupted restart bytes")


@contextmanager
def restarted_fixture(fixture, update, check, contents, done=257, attempt=257):
    # SQLite publishes two empty headers before clearing the old counters.
    # Recreate that boundary with real SQLite images and a database-only reader.
    with fixture() as (path, writer, reader, peer, source, log, index):
        writer.execute("PRAGMA synchronous=NORMAL")
        writer.executemany(update, [()] * 257)
        unbackfilled = contents(source)
        if writer.execute("PRAGMA wal_checkpoint(FULL)").fetchone() != (0, 257, 257):
            raise ValueError("expected a fully backfilled WAL")
        reader.execute("BEGIN")
        check(reader, 257)
        files = source, log, index
        _, retained, previous = map(contents, files)
        if writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() != (0, 0, 0):
            raise ValueError("could not prepare a restarted index")
        finished = contents(index)
        if finished[:48] != finished[48:96] or any(finished[16:20]):
            raise ValueError("expected matching empty WAL index headers")
        _put(log, retained)
        _put(index, struct.pack("<I", done) + previous[100:120], 96)
        _put(index, struct.pack("<I", attempt), 128)
        yield path, writer, reader, peer, files, unbackfilled, finished


def _later_commit(path, base, raw, update, check, connect):
    other = path.with_name("later.db")
    wal = other.with_name(other.name + "-wal")
    other.write_bytes(base)
    wal.write_bytes(raw)
    with closing(connect(other)) as db:
        db.execute(update)
        check(db, 258)
        extended = wal.read_bytes()
        if len(extended) <= len(raw) or not extended.startswith(raw):
            raise ValueError("expected SQLite to append a commit in the retained generation")
    return extended


def restarted_index(fixture, probe, update, check, connect, contents):
    layouts = ((257, 257), (256, 257), (0, 257), (0, 256), (0, 0))
    for done, attempt in layouts:
        with restarted_fixture(fixture, update, check, contents, done, attempt) as state:
            path, writer, reader, peer, files, unbackfilled, finished = state
            base = contents(files[0])
            if (done, attempt) == layouts[0]:
                # The restart metadata can agree while a committed page is missing.
                if unbackfilled == base or len(unbackfilled) != len(base):
                    raise ValueError("expected equal-length main images with different page bytes")
                def unchanged(expected):
                    before = tuple(map(contents, files))
                    if probe(path, code=expected) != ((1, -1, -1) if expected == 0 else None):
                        raise ValueError("unverified restart was accepted")
                    if tuple(map(contents, files)) != before:
                        raise ValueError("unverified restart changed the files")

                raw = contents(files[1])
                _put(files[1], _later_commit(path, unbackfilled, raw, update, check, connect))
                unchanged(0)
                os.ftruncate(files[1].fileno(), len(raw))
                _put(files[0], unbackfilled)
                unchanged(3)
                _put(files[0], base)
            if probe(path) != (0, 0, 0) or tuple(map(contents, files)) != (base, b"", finished):
                raise ValueError(f"could not finish the empty WAL index with counters {(done, attempt)}")
            check(reader, 257)
            writer.execute(update)
            check(reader, 257)
            check(peer, 258)
            reader.rollback()
            check(reader, 258)
    return len(layouts)
