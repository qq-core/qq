"""Compare locked rollback transactions and recovery of torn SQLite fixtures with SQLite itself."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tempfile
from threading import Barrier
from time import monotonic, sleep

if __package__:
    from .driver import run_fault
else:
    from driver import run_fault

MAGIC = bytes.fromhex("d9 d5 05 f9 20 a1 63 d7")


def journal(path):
    return path.with_name(path.name + "-journal")


def fixture(path, size):
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"PRAGMA page_size={size}")
        db.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, data BLOB)")
        db.executemany("INSERT INTO t VALUES (?,?)", ((i, bytes([i]) * (3 * size // 5)) for i in range(1, 19)))
        db.commit()
    return path.read_bytes()


def spill(path, mode, initial=False):
    db = sqlite3.connect(path)
    selected = db.execute("PRAGMA journal_mode=" + mode).fetchone()[0]
    if selected != mode.lower():
        raise ValueError(f"journal mode {mode} unavailable")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA cache_size=3")
    db.execute("PRAGMA cache_spill=ON")
    if initial:
        db.execute("PRAGMA page_size=512")
    db.execute("BEGIN IMMEDIATE")
    if initial:
        db.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, data BLOB)")
        db.executemany("INSERT INTO t VALUES (?, zeroblob(360))", ((i,) for i in range(1, 25)))
    else:
        db.execute("UPDATE t SET data=zeroblob(length(data))")
    os._exit(0)  # Release the locks without letting SQLite roll back.


def observe(path, expected, version=0):
    with closing(sqlite3.connect(path)) as db:
        result = db.execute("PRAGMA integrity_check").fetchall()
        if result != [("ok",)]:
            raise ValueError(f"{path.name} failed integrity_check: {result[:3]}")
        if db.execute("PRAGMA user_version").fetchone()[0] != version:
            raise ValueError(f"unexpected rollback version in {path}")
        size = db.execute("PRAGMA page_size").fetchone()[0]
        rows = db.execute("SELECT * FROM t ORDER BY id").fetchall()
        if rows != [(i, bytes([i]) * (3 * size // 5)) for i in range(1, 19)]:
            raise ValueError(f"{path.name} row mismatch")
    if expected is not None and path.read_bytes() != expected:
        raise ValueError(f"{path.name} database image differs")


def prepare(path, data, log):
    path.write_bytes(data)
    journal(path).write_bytes(log)


def invoke(exe, path, bump=False, codes=(0,), injection=None, target=None):
    args = [exe, path] + (["bump"] if bump else [])
    if injection:
        lib, spec = injection
        proc = run_fault(args, lib, spec, target, stdout=subprocess.PIPE, timeout=15)
        if target is not None and proc.returncode == 88:
            raise ValueError(f"{spec} did not target {target.name}")
    else:
        proc = subprocess.run(args, timeout=15)
    if proc.returncode not in codes:
        raise ValueError(f"unexpected exit {proc.returncode}, {args}, wanted {codes}, injection={injection}")
    return proc


def compare(exe, path, damaged, log, original, version=0):
    prepare(path, damaged, log)
    invoke(exe, path)
    # Check the bytes before opening SQLite so its own recovery cannot mask a missing QQ write.
    if path.read_bytes() != original or journal(path).stat().st_size:
        raise ValueError("QQ recovery did not restore and retire the journal")
    observe(path, original, version)
    prepare(path, damaged, log)
    observe(path, original, version)
    journal(path).unlink(missing_ok=True)


def image(data, size, sector, seed=0xFFFFFFFE, records=None):
    pages = len(data) // size
    count = pages if records is None else records
    header = struct.pack(">8s5I", MAGIC, count, seed, pages, sector, size)
    out = bytearray(header.ljust(sector, b"\x00"))
    for i in range(count):
        page = data[i * size:(i + 1) * size]
        check = (seed + sum(page[size - 200:0:-200])) & 0xFFFFFFFF
        out += struct.pack(">I", i + 1) + page + struct.pack(">I", check)
    return bytes(out)


def replace(data, pos, value):
    return data[:pos] + struct.pack(">I", value) + data[pos + 4:]


def reject(exe, path, db, log):
    prepare(path, db, log)
    invoke(exe, path, codes=(3, 6))
    if path.read_bytes() != db or journal(path).read_bytes() != log:
        raise ValueError("invalid rollback input was modified")


def malformed(exe, path, database, log, size, sector):
    last = len(log) - size - 8
    for n in (1, 7, 8, 12, 16, 27, 28, sector - 1, sector + 4, last, last + size, len(log) - 1):
        reject(exe, path, database, log[:n])
    pages = len(database) // size
    for pos, bad in ((8, 0), (8, pages - 1), (8, 0xFFFFFFFE), (16, 0), (16, 0xFFFFFFFF), (20, 0), (24, 513),
                     (sector, 0), (last, 1), (last, 0xFFFFFFFF)):
        reject(exe, path, database, replace(log, pos, bad))
    for pos in (last + 4 + size - 200, len(log) - 1):
        reject(exe, path, database, log[:pos] + bytes([log[pos] ^ 1]) + log[pos + 1:])
    name = b"bundle-mj ABCDEF012"
    trailer = struct.pack(">I", (1 << 30) // size + 1) + name + struct.pack(">II", len(name), sum(name)) + MAGIC
    reject(exe, path, database, log + trailer)
    # A repeated checksum error can make two active records appear to share an old seed.
    uncounted = replace(log, 8, 0xFFFFFFFF)
    for offset in (last - 4, len(log) - 4):
        checksum, = struct.unpack_from(">I", uncounted, offset)
        uncounted = replace(uncounted, offset, (checksum + 1) & 0xFFFFFFFF)
    reject(exe, path, database, uncounted)


def interrupts(exe, path, original, damaged, log, bumped, fault):
    sidecar = journal(path)
    before = damaged + b"extra"

    def preimage(data, spec):
        # The header update journals every page in the first 4096-byte sector.
        seed = int.from_bytes(data[12:16], "big")
        if data != image(original, 512, 4096, seed, records=8):
            raise ValueError(f"incomplete journal preimage at {spec}")

    def stop(spec, target, bump=False):
        identify = spec.endswith("identify")
        if identify:
            names = set(path.parent.iterdir())
        code = 0 if spec.endswith("short") else 5 if spec.endswith("fail") else 86
        proc = invoke(exe, path, bump=bump, codes=(code,), injection=(fault, spec), target=target)
        if identify:
            # The stage has a random name. Match the descriptor to the only
            # new file before opening SQLite or allowing a retry.
            staged = set(path.parent.iterdir()) - names
            if len(staged) != 1:
                raise ValueError("expected a single unpublished journal")
            stage = staged.pop()
            stat = stage.stat()
            if tuple(map(int, proc.stdout.split())) != (stat.st_dev, stat.st_ino):
                raise ValueError("first sync did not target the staged journal")
            preimage(stage.read_bytes(), spec)
        return path.read_bytes(), sidecar.read_bytes()

    # Inspect both files before retrying. Replaying the journal can hide a
    # premature sync or a missing write in the interrupted operation.
    for point, target, expected, remaining in (
        ("fsync:1", sidecar, before, log),
        ("ftruncate:1", path, original + b"extra", log),
        ("fsync:2", path, original, log),
        ("ftruncate:2", sidecar, original, log),
        ("fsync:3", sidecar, original, b""),
    ):
        for action in ("kill", "fail"):
            prepare(path, before, log)
            spec = f"{point}:{action}"
            db, raw = stop(spec, target)
            if (db, raw) != (expected, remaining):
                raise ValueError(f"wrong rollback images at {spec}")
            compare(exe, path, db, raw, original)

    # The staged preimage must reach disk before rename. The directory sync
    # publishes that name before the database changes.
    for point, target, expected, hot in (
        ("fsync:1", None, original, False),
        ("fsync:2", path.parent, original, True),
        ("fsync:3", path, bumped, True),
        ("ftruncate:1", sidecar, bumped, True),
        ("fsync:4", sidecar, bumped, False),
    ):
        for action in ("identify" if point == "fsync:1" else "kill", "fail"):
            prepare(path, original, b"")
            spec = f"{point}:{action}"
            db, raw = stop(spec, target, True)
            if db != expected or bool(raw) != hot:
                raise ValueError(f"wrong publication images at {spec}")
            if hot:
                preimage(raw, spec)
            committed = point == "fsync:4"
            compare(exe, path, db, raw, bumped if committed else original, int(committed))

    for bump, writes in ((False, ("1:fail", "1:short", "2:tear", "3:kill")),
                         (True, ("1:fail", "1:kill", "1:tear", "1:short"))):
        for write in writes:
            prepare(path, original if bump else before, b"" if bump else log)
            spec = f"pwrite:{write}"
            db, raw = stop(spec, path, bump)
            complete = write.endswith("short")
            if bump and not complete:
                preimage(raw, spec)
            elif raw != (b"" if complete else log):
                raise ValueError(f"wrong journal after {spec}")
            committed = bump and complete
            compare(exe, path, db, raw, bumped if committed else original, int(committed))


def contend(exe, path, original):
    prepare(path, original, b"")
    with closing(sqlite3.connect(path)) as db:
        for begin in ("BEGIN", "BEGIN IMMEDIATE"):
            db.execute(begin)
            db.execute("SELECT count(*) FROM t").fetchone()
            invoke(exe, path, bump=True, codes=(4,))
            db.rollback()
    if path.read_bytes() != original:
        raise ValueError("a blocked writer changed the database")
    barrier = Barrier(3)
    rounds = 8
    busy_seconds = 10

    def qq_writer():
        barrier.wait(timeout=10)
        for step in range(rounds):
            # A fixed number of nonblocking opens can expire during a single SQLite commit.
            deadline = monotonic() + busy_seconds
            attempts = 0
            while invoke(exe, path, bump=True, codes=(0, 4)).returncode == 4:
                attempts += 1
                left = deadline - monotonic()
                if left <= 0:
                    raise TimeoutError(f"rollback round {step + 1} busy for {busy_seconds}s after {attempts} attempts")
                sleep(min(0.005, left))

    def sqlite_writer():
        with closing(sqlite3.connect(path, timeout=busy_seconds)) as db:
            barrier.wait(timeout=10)
            for _ in range(rounds):
                db.execute("BEGIN IMMEDIATE")
                v = db.execute("PRAGMA user_version").fetchone()[0]
                db.execute(f"PRAGMA user_version={v + 1}")
                db.commit()

    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(worker) for worker in (qq_writer, sqlite_writer, qq_writer)]
        for job in jobs:
            job.result(timeout=45)
    observe(path, None, 3 * rounds)


def inactive(exe, path, original):
    prepare(path, original, b"")
    with closing(sqlite3.connect(path)) as db:
        db.execute("BEGIN")
        db.execute("SELECT count(*) FROM t").fetchone()
        for log in (b"", bytes(512), image(original, 512, 512)):
            journal(path).write_bytes(log)
            invoke(exe, path, codes=(4,) if log.startswith(MAGIC) else (0,))
            if journal(path).read_bytes() != log:
                raise ValueError("recovery modified the journal while another reader held SHARED")
        db.rollback()
    observe(path, original)


def shrink(exe, path, original, size):
    # Journal finalization can precede truncation. A header-only update must
    # neither expose those extra pages nor discard them on commit.
    for tail in (original[-size:], original[-73:]):
        before = original + tail
        prepare(path, before, b"")
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA user_version=1")
            db.commit()
        expected = path.read_bytes()
        prepare(path, before, b"")
        invoke(exe, path, bump=True)
        observe(path, expected, 1)
    for cut in (1, size):
        short = original[:-cut]
        prepare(path, short, b"")
        invoke(exe, path, bump=True, codes=(3,))
        if path.read_bytes() != short or journal(path).stat().st_size:
            raise ValueError("writer accepted a missing logical page")


def recover_shrink(exe, path, original, size, fault):
    # SQLite journals the rounded physical size even if the header hides an old tail.
    for tail in (size, 73):
        before = original + original[-tail:]
        prepare(path, before, b"")
        subprocess.run([sys.executable, "-B", __file__, "--spill", path, "delete"], check=True, timeout=20)
        damaged = path.read_bytes()
        log = journal(path).read_bytes()
        logical = struct.unpack_from(">I", original, 28)[0]
        physical = struct.unpack_from(">I", log, 16)[0]
        if damaged == before or not log.startswith(MAGIC) or physical != logical + 1:
            raise ValueError("expected a SQLite spill with a hidden trailing page")
        reject(exe, path, damaged[:len(original)], log)
        compare(exe, path, damaged, log, before)
        if tail < size:
            header = struct.pack(">8s5I", MAGIC, 0, 1, physical, size, size).ljust(size, b"\0")
            compare(exe, path, before, header, before)
        if fault:
            prepare(path, before, b"")
            invoke(exe, path, bump=True, codes=(86,), injection=(fault, "pwrite:1:tear"))
            torn = path.read_bytes()
            log = journal(path).read_bytes()
            if torn == before or not log.startswith(MAGIC) or struct.unpack_from(">I", log, 16)[0] != physical:
                raise ValueError("the writer failed to publish the original physical page count")
            compare(exe, path, torn, log, before)


def recover_initial(exe, path, fault):
    for mode in ("delete", "truncate", "persist"):
        prepare(path, b"", b"")
        subprocess.run([sys.executable, "-B", __file__, "--spill-initial", path, mode], check=True, timeout=20)
        damaged, log = path.read_bytes(), journal(path).read_bytes()
        if not damaged or len(log) < 28 or not log.startswith(MAGIC):
            raise ValueError(f"expected a SQLite spill during initialization in {mode}")
        if struct.unpack_from(">I", log, 16)[0] != 0:
            raise ValueError("expected an empty database preimage")
        if fault and mode == "delete":
            invoke(exe, path, codes=(5,), injection=(fault, "ftruncate:1:fail"))
            if path.read_bytes() != damaged or journal(path).read_bytes() != log:
                raise ValueError("failed truncation changed the database or journal")
        invoke(exe, path)
        if path.stat().st_size or journal(path).stat().st_size:
            raise ValueError("QQ recovery did not restore the empty database")
        prepare(path, damaged, log)
        with closing(sqlite3.connect(path)) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite did not recover the initial transaction")
            if db.execute("SELECT count(*) FROM sqlite_schema").fetchone() != (0,):
                raise ValueError("initial transaction unexpectedly survived")
        if path.stat().st_size:
            raise ValueError("SQLite did not restore the empty database")


def boundaries(exe, path, original):
    size = 512
    # Invalidate the header page count as in a legacy database. Publishing
    # version-valid-for must not accidentally make the stale value current.
    stale = replace(replace(original, 28, 1), 92, 0)
    prepare(path, stale, b"")
    invoke(exe, path, bump=True)
    observe(path, None, 1)
    if struct.unpack_from(">I", path.read_bytes(), 28)[0] != len(original) // size:
        raise ValueError("stale database page count republished")

    # A page record's last payload word and checksum can equal the journal magic.
    # This complete record does not refer to a super-journal.
    path.unlink()
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA page_size=512")
        db.execute("PRAGMA user_version=7")
    blank = path.read_bytes()[:-4] + MAGIC[:4]
    seed = (int.from_bytes(MAGIC[4:], "big") - sum(blank[size - 200:0:-200])) & 0xFFFFFFFF
    marked = image(blank, size, size, seed)
    if not marked.endswith(MAGIC):
        raise ValueError("expected marker at end of final record")
    prepare(path, blank[:90], marked)
    invoke(exe, path)
    if path.read_bytes() != blank:
        raise ValueError("final record mistaken for a super-journal")
    with closing(sqlite3.connect(path)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("invalid final-record fixture")


def run(exe, folder, fault=None):
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        exercise(exe, Path(tmp), fault)


def exercise(exe, folder, fault):
    for size, mode in ((512, "delete"), (4096, "truncate"), (65536, "persist")):
        path = folder / f"journal-{size}.db"
        original = fixture(path, size)
        subprocess.run([sys.executable, "-B", __file__, "--spill", path, mode], check=True, timeout=20)
        damaged = path.read_bytes()
        log = journal(path).read_bytes()
        if damaged == original or not log.startswith(MAGIC):
            raise ValueError(f"SQLite did not spill with {mode}/{size}")
        count, seed, _, sector, page = struct.unpack_from(">5I", log, 8)
        end = sector + count * (size + 8)
        boundary = (end + sector - 1) // sector * sector
        if page != size or log[boundary:boundary + 8] != MAGIC:
            raise ValueError("expected multiple published journal headers")
        invoke(exe, path, bump=True, codes=(4,))
        if path.read_bytes() != damaged or journal(path).read_bytes() != log:
            raise ValueError("a new writer overwrote a hot journal")
        compare(exe, path, damaged, log, original)
        # A PERSIST writer can exit before it overwrites old journal sectors.
        partial = bytearray(original)
        for offset in range(sector, end, size + 8):
            pg = struct.unpack_from(">I", log, offset)[0] - 1
            partial[pg * size:(pg + 1) * size] = damaged[pg * size:(pg + 1) * size]
        stale = image(original, size, sector, seed ^ 0xFFFFFFFF)
        compare(exe, path, bytes(partial), log[:end] + stale[end:], original)
        reject(exe, path, damaged[:size], log)
        reject(exe, path, damaged, replace(log, boundary + 16, 0))
        reject(exe, path, damaged, replace(log, boundary, 0xD9D505FB))
        full = image(original, size, 4096)
        for partial in (damaged[:size + 17], damaged + b"extra"):
            compare(exe, path, partial, full, original)
        compare(exe, path, damaged, replace(full, 8, 0xFFFFFFFF), original)
        if size == 512:
            malformed(exe, path, damaged, full, size, 4096)
        prepare(path, original, b"")
        inode = path.stat().st_ino
        invoke(exe, path, bump=True)
        if path.stat().st_ino != inode or journal(path).stat().st_size:
            raise ValueError("database replaced or rollback commit incomplete")
        bumped = path.read_bytes()
        observe(path, bumped, 1)
        if fault and size == 512:
            interrupts(exe, path, original, damaged, log, bumped, fault)
        shrink(exe, path, original, size)
        if size == 512:
            recover_shrink(exe, path, original, size, fault)
            inactive(exe, path, original)
            boundaries(exe, path, original)
        if size == 4096:
            contend(exe, path, original)
    recover_initial(exe, folder / "journal-initial.db", fault)
    print(f"PASS {exe.name} rollback, 8 SQLite spills, 27 comparisons, 43 rejected layouts, 24 updates"
          + (", 31 injected faults" if fault else ""))


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] in ("--spill", "--spill-initial"):
        spill(*sys.argv[2:], initial=sys.argv[1] == "--spill-initial")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--fault", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        run(args.exe.resolve(), Path(tmp).resolve(), args.fault.resolve() if args.fault else None)
