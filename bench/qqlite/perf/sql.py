"""Compare prepared SQL on SQLite 3.55 files with one executable per provider.

Compile sql.c once with the 3.55.0 headers. Link the same object to each SQLite-compatible library.
Run with --program sqlite=PATH --program other=PATH. SQLite must also back the Python interpreter.
The read workloads include a join on indexed columns. Each provider chooses its own plan.
For one committed frame and one uncommitted version of the same leaf, pass --case wal --wal-spill LIBSQLITE3.
Cold and warm reopen refer to Linux file page residency. Neither flushes the device cache.
Every run checks the encoded rows and reopened contents. Use --exact-files to require identical file layouts too.
"""

from contextlib import closing, contextmanager
import ctypes
from hashlib import sha256
import json
import mmap
import multiprocessing
import os
from pathlib import Path
import random
import shutil
import sqlite3
from statistics import median
import struct
import subprocess
import sys
import tempfile
from time import perf_counter_ns

from common import SQLITE_ID, arguments, measure, positive, setup

MAX_WORDS = 1 << 24  # Same bound as the two int64 vectors in sql.c.
SETTINGS = ("PRAGMA synchronous=FULL", "PRAGMA cache_size=-2048", "PRAGMA wal_autocheckpoint=1000")
DELTA = 13
COMMITTED = f"UPDATE t SET amount=amount+{DELTA} WHERE id=1"
PENDING = "UPDATE t SET amount=amount+19 WHERE id=1"
POINT = "SELECT id,bucket,amount FROM t WHERE id=?1"
CASES = {
    "point": ("read", POINT),
    "range": ("read", "SELECT id,amount FROM t WHERE id BETWEEN ?1 AND ?1+31 ORDER BY id"),
    "bulk": ("write", "INSERT INTO t VALUES(?1,?1%127,?1*617-300000)"),
    "join": ("read", "SELECT t.id,t.amount,g.weight FROM groups_t g JOIN t ON t.bucket=g.id "
                     "WHERE g.id=?1 ORDER BY t.id"),
    "aggregate": ("read", "SELECT bucket,count(*),sum(amount) FROM t WHERE id>=?1 GROUP BY bucket ORDER BY bucket"),
    "update": ("write", "UPDATE t SET amount=amount+100 WHERE id=?1"),
    "delete": ("write", "DELETE FROM t WHERE id=?1"),
    "wal": ("read", POINT),
    "cold": ("reopen", POINT),
    "warm": ("reopen", POINT),
}


def bindings(case, rows, batch, seed):
    rng = random.Random(seed)
    keys = rng.sample(range(1, rows + 1), batch)
    if case == "bulk":
        return list(range(rows + 1, rows + 1 + batch))
    if case == "join":
        return [key % 127 for key in keys]
    if case == "aggregate":
        return keys[:4]
    if case in ("cold", "warm"):
        return keys[:1]
    if case == "wal":
        if 1 in keys:
            keys[keys.index(1)] = keys[0]
        keys[0] = 1
    return keys


def configure(db):
    for statement in SETTINGS:
        db.execute(statement)


def seed_database(path, page, journal, rows):
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"PRAGMA page_size={page}")
        db.execute("PRAGMA journal_mode=" + journal)
        configure(db)
        db.execute("CREATE TABLE t(id INTEGER PRIMARY KEY,bucket INTEGER,amount INTEGER)")
        db.execute("CREATE INDEX ix ON t(bucket)")
        db.execute("CREATE TABLE groups_t(id INTEGER PRIMARY KEY,weight INTEGER)")
        db.executemany("INSERT INTO groups_t VALUES(?,?)", ((i, i * 11 + 3) for i in range(127)))
        db.executemany(CASES["bulk"][1], ({"1": i} for i in range(1, rows + 1)))
        db.commit()


def connect(path, writable=False):
    mode = "rw" if writable else "ro"
    return sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)


def snapshot(path):
    with closing(connect(path)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        queries = ("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY rowid",
                   "SELECT * FROM t NOT INDEXED ORDER BY id", "SELECT * FROM groups_t ORDER BY id",
                   "PRAGMA page_size", "PRAGMA journal_mode")
        # Serialize before comparison so a wrong numeric type cannot compare equal in Python.
        state = [db.execute(sql).fetchall() for sql in queries]
        return json.dumps(state, separators=(",", ":"), allow_nan=False).encode()


def oracle(path, case, sql, keys, writable=False):
    # Use the same width, integer fields and end marker as the native runner.
    expected = bytearray()
    remaining = MAX_WORDS - len(keys)  # Reserve one end marker per binding.
    write = CASES[case][0] == "write" or case == "wal"
    with closing(connect(path, write or writable)) as db:
        configure(db)
        if case == "wal":
            commit_frame(db)
        elif write:
            db.execute("BEGIN IMMEDIATE")
        if case == "join":
            plan = db.execute("EXPLAIN QUERY PLAN " + sql, {"1": keys[0]}).fetchall()
            if not any("USING INDEX ix" in row[-1] for row in plan):
                raise ValueError(f"SQLite did not use the join index, {plan}")
        for key in keys:
            for row in db.execute(sql, {"1": key}):
                remaining -= len(row) + 1
                if remaining < 0:
                    raise ValueError(f"{case} exceeds the driver result limit, reduce --batch or --rows")
                expected.extend(struct.pack(f"={len(row)+1}q", len(row), *row))
            expected.extend(struct.pack("=q", 0))
        db.commit()
    # A read-only SQLite reopen can create an empty WAL. Compare files before reopening.
    return bytes(expected), database_files(path), snapshot(path)


def commit_frame(db):
    db.execute(COMMITTED)
    db.commit()


@contextmanager
def writer(path, library):
    if not library:
        with closing(sqlite3.connect(path)) as db:
            configure(db)
            commit_frame(db)
            db.execute("BEGIN IMMEDIATE")
            db.execute(PENDING)
            yield
            db.rollback()
        return

    # Python's connection has no cacheflush method. Use the public API on a separate reference connection.
    lib = ctypes.CDLL(str(library.resolve()))
    lib.sqlite3_sourceid.restype = ctypes.c_char_p
    if lib.sqlite3_sourceid() != SQLITE_ID.encode():
        raise ValueError("the spill writer needs the SQLite 3.55.0 reference library")
    ptr = ctypes.c_void_p
    lib.sqlite3_open_v2.argtypes = ctypes.c_char_p, ctypes.POINTER(ptr), ctypes.c_int, ctypes.c_char_p
    lib.sqlite3_exec.argtypes = ptr, ctypes.c_char_p, ptr, ptr, ptr
    lib.sqlite3_db_cacheflush.argtypes = [ptr]
    lib.sqlite3_close.argtypes = [ptr]
    handle = ptr()

    def check(code):
        if code != sqlite3.SQLITE_OK:
            raise ValueError(f"SQLite spill writer returned {code}")

    try:
        check(lib.sqlite3_open_v2(os.fsencode(path), ctypes.byref(handle), 2, None))
        for statement in (*SETTINGS, COMMITTED, "BEGIN IMMEDIATE", PENDING):
            check(lib.sqlite3_exec(handle, statement.encode(), None, None, None))
        check(lib.sqlite3_db_cacheflush(handle))
        yield
        check(lib.sqlite3_exec(handle, b"ROLLBACK", None, None, None))
    finally:
        if handle:
            check(lib.sqlite3_close(handle))


def verify_wal(data, stride):
    magic, version = struct.unpack_from(">II", data)
    if magic not in (0x377f0682, 0x377f0683) or version != 3007000:
        raise ValueError("unexpected WAL header")
    pair = struct.Struct(">II" if magic & 1 else "<II")
    a = b = 0

    def update(chunk):
        nonlocal a, b
        for x, y in pair.iter_unpack(chunk):
            a = (a + x + b) & 0xffffffff
            b = (b + y + a) & 0xffffffff

    update(data[:24])
    if (a, b) != struct.unpack_from(">II", data, 24):
        raise ValueError("wrong WAL header checksum")
    for pos in range(32, len(data), stride):
        update(data[pos:pos + 8])
        update(data[pos + 24:pos + stride])
        if (a, b) != struct.unpack_from(">II", data, pos + 16):
            raise ValueError("wrong WAL frame checksum")


def wal_frames(wal, page, spill):
    data = wal.read_bytes()
    stride = 24 + page
    if len(data) != 32 + stride * (2 if spill else 1) or int.from_bytes(data[8:12], "big") != page:
        raise ValueError("unexpected WAL length or page size")
    verify_wal(data, stride)
    leaf, commit = struct.unpack_from(">II", data, 32)
    if not 0 < leaf <= commit or data[40:48] != data[16:24]:
        raise ValueError("missing committed WAL frame")
    if spill:
        offset = 32 + stride
        if struct.unpack_from(">II", data, offset) != (leaf, 0) or data[offset + 8:offset + 16] != data[16:24]:
            raise ValueError("expected an uncommitted version of the same leaf")
        if data[56:offset] == data[offset + 24:]:
            raise ValueError("pending WAL frame did not change the leaf")
    return data


def read_snapshot(path, channel):
    with channel:
        with closing(sqlite3.connect(path, timeout=0)) as db:
            configure(db)
            db.execute("BEGIN")
            before = db.execute(POINT, {"1": 1}).fetchall()
            channel.send(before)
            try:
                channel.recv()
            except EOFError:
                return
            held = db.execute(POINT, {"1": 1}).fetchall()
            db.rollback()
            latest = db.execute(POINT, {"1": 1}).fetchall()
        channel.send((held, latest))


@contextmanager
def pinned_reader(path, pin):
    if not pin:
        yield None
        return
    # A separate process keeps its locks independent of the writer and its SQLite library.
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    reader = context.Process(target=read_snapshot, args=(path, child))
    reader.start()
    child.close()
    try:
        if not parent.poll(15):
            raise ValueError("snapshot reader did not start")
        before = parent.recv()

        def verify():
            parent.send(True)
            if not parent.poll(15):
                raise ValueError("snapshot reader did not finish")
            held, latest = parent.recv()
            if any(type(v) is not int for rows in (before, held, latest) for row in rows for v in row):
                raise ValueError("expected integer snapshot values")
            if len(before) != 1 or held != before:
                raise ValueError("the pinned reader lost its original snapshot")
            key, bucket, amount = before[0]
            if latest != [(key, bucket, amount + DELTA)]:
                raise ValueError("the fresh snapshot differs from the committed update")

        yield verify
    finally:
        parent.close()
        reader.join(15)
        if reader.is_alive():
            reader.terminate()
            reader.join()
    if reader.exitcode:
        raise ValueError(f"snapshot reader returned {reader.exitcode}")


@contextmanager
def active_writer(path, enabled, args):
    if not enabled:
        yield
        return
    # Keep this descriptor open until SQLite releases the writer's POSIX locks.
    # Its last-close checkpoint could otherwise hide a read that modified the main image.
    with path.open("rb") as image, pinned_reader(path, args.wal_pin) as verify, writer(path, args.wal_spill):
        original = image.read()
        wal = Path(str(path) + "-wal")
        identity = wal.stat()
        before = wal_frames(wal, args.page, args.wal_spill)
        yield
        image.seek(0)
        if not os.path.samestat(os.fstat(image.fileno()), path.stat()) or image.read() != original:
            raise ValueError("the main database changed during the WAL read")
        if not os.path.samestat(identity, wal.stat()) or wal.read_bytes() != before:
            raise ValueError("the WAL changed during the read")
        if verify:
            verify()


def cache_state(path, cold):
    # Touch or evict only this private file. Verify Linux page residency before open.
    with path.open("r+b") as f:
        size = path.stat().st_size
        if cold:
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        else:
            f.read()
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_COPY) as m:
            address = ctypes.addressof(ctypes.c_char.from_buffer(m))
            count = (size + mmap.PAGESIZE - 1) // mmap.PAGESIZE
            flags = (ctypes.c_ubyte * count)()
            lib = ctypes.CDLL(None, use_errno=True)
            if lib.mincore(ctypes.c_void_p(address), ctypes.c_size_t(size), flags):
                raise OSError(ctypes.get_errno(), "mincore failed")
            resident = sum(value & 1 for value in flags)
    if resident != (0 if cold else count):
        raise ValueError(f"unexpected page cache state, {resident} of {count} pages resident")


def database_files(path):
    # Compare the main image and persistent journal bytes. The shared lock table is transient.
    return {suffix: file.read_bytes() for suffix in ("", "-journal", "-wal")
            if (file := Path(str(path) + suffix)).is_file()}


def benchmark(root, template, case, args, programs, providers):
    mode, sql = CASES[case]
    operation = mode + "-rw" if args.read_write and mode != "write" else mode
    flags = "READWRITE" if args.read_write or mode == "write" else "READONLY"
    keys = bindings(case, args.rows, args.batch, args.seed)
    data = "".join(f"{n}\n" for n in keys).encode()
    journal = "wal" if case == "wal" else args.journal
    with tempfile.TemporaryDirectory(dir=root) as work:
        reference = shutil.copyfile(template, Path(work) / "ref.db")
        expected, files, state = oracle(reference, case, sql, keys, args.read_write)
    different = {name: set() for name in programs}

    def run(name, exe):
        with tempfile.TemporaryDirectory(dir=root) as work:
            path = Path(work) / "test.db"
            shutil.copyfile(template, path)
            # Keep dirty pages from setup out of the first measured transaction.
            with path.open("r+b") as clone:
                os.fsync(clone.fileno())
            with active_writer(path, case == "wal", args):
                if mode == "reopen":
                    cache_state(path, case == "cold")
                start = perf_counter_ns()
                cmd = [exe, path, operation, str(args.page), journal, sql]
                p = subprocess.run(cmd, input=data, capture_output=True, timeout=120)
                wall = perf_counter_ns() - start
                if p.returncode or p.stderr:
                    raise ValueError(f"{name} failed {case} ({p.returncode}) {p.stderr[:400]!r}")
                source, row, results = p.stdout.split(b"\n", 2)
                ns, connection = map(int, row.split())
                if not source or providers.setdefault(name, source.decode()) != source.decode():
                    raise ValueError(f"{name} changed provider")
                if not 0 < ns <= connection <= wall or mode == "reopen" and ns != connection:
                    raise ValueError(f"{name} has invalid timing for {case}")
                if results != expected:
                    raise ValueError(f"{name} returned different bytes for {case}")
            actual = database_files(path)
            for suffix in files.keys() | actual.keys():
                if actual.get(suffix) != files.get(suffix):
                    different[name].add("db" + suffix)
            if args.exact_files and different[name]:
                details = sorted(different[name])
                raise ValueError(f"{name} produced different database or journal bytes for {case} {details}")
            if snapshot(path) != state:
                raise ValueError(f"{name} changed database contents for {case}")
        return dict(elapsed_ns=ns, connection_ns=connection, batch_wall_ns=wall)

    timings = measure(programs, args.rounds, run)
    for name, result in timings.items():
        result["files_match_sqlite"] = not different[name]
        result["different_files"] = sorted(different[name])
        for field in ("connection_ns", "batch_wall_ns"):
            result["median_" + field] = median(sample[field] for sample in result["samples"])
    return dict(sql=sql, mode=mode, open_flags=flags, journal=journal, bindings=len(keys),
                bindings_sha256=sha256(data).hexdigest(),
                input_sha256=sha256(template.read_bytes()).hexdigest(), state_sha256=sha256(state).hexdigest(),
                output_sha256=sha256(expected).hexdigest(), programs=timings)


def libraries(exe):
    # A driver digest alone cannot identify code in dynamic libraries.
    if not sys.platform.startswith("linux") or not shutil.which("ldd"):
        return None
    result = subprocess.run(["ldd", exe], capture_output=True, text=True, timeout=10)
    if result.returncode:
        return None
    digests = {}
    for line in result.stdout.splitlines():
        name, sep, target = line.partition(" => ")
        path = Path((target if sep else line).rsplit(" (", 1)[0].strip())
        if path.is_absolute():
            digests[name.strip() if sep else str(path)] = sha256(path.read_bytes()).hexdigest()
    return digests


def main():
    parser = arguments(__doc__)
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument("--rows", type=positive, default=4096)
    parser.add_argument("--batch", type=positive, default=128, help="maximum bindings per statement")
    parser.add_argument("--page", type=int, choices=[1 << n for n in range(9, 17)], default=4096)
    parser.add_argument("--journal", choices=("delete", "wal"), default="delete")
    parser.add_argument("--seed", type=int, default=13091)
    parser.add_argument("--read-write", action="store_true",
                        help="open reads and reopens with SQLITE_OPEN_READWRITE, keeping the same statements")
    parser.add_argument("--wal-pin", action="store_true",
                        help="hold a SQLite reader on the old snapshot throughout the active writer case")
    parser.add_argument("--wal-spill", type=Path, metavar="LIBSQLITE3",
                        help="flush an uncommitted frame in the wal case with the reference SQLite shared library")
    parser.add_argument("--exact-files", action="store_true",
                        help="require identical database, rollback journal and WAL files before reopening")
    args = parser.parse_args()
    if args.batch > MAX_WORDS:
        parser.error(f"batch exceeds the driver limit of {MAX_WORDS} bindings")
    if args.batch > args.rows:
        parser.error("batch exceeds row count")
    selected = dict.fromkeys(args.case or CASES)
    if not sys.platform.startswith("linux") and ("cold" in selected or "warm" in selected):
        parser.error("cold and warm runs require Linux mincore, select other cases with --case")
    programs, report = setup(args)
    if (args.wal_pin or args.wal_spill) and "wal" not in selected:
        parser.error("--wal-pin and --wal-spill need the wal case")
    if "wal" in selected:
        report["wal_pinned_reader"] = args.wal_pin
        report["wal_uncommitted_frames"] = int(bool(args.wal_spill))
        if args.wal_spill:
            report["wal_writer_sha256"] = sha256(args.wal_spill.read_bytes()).hexdigest()
    report["exact_files_required"] = args.exact_files
    providers, results = {}, {}
    linked = {k: libraries(v) for k, v in programs.items()}
    identities = {(report["executable_sha256"][k], tuple(sorted((libs or {}).values()))) for k, libs in linked.items()}
    if len(identities) != len(programs):
        parser.error("two programs have identical executable and library hashes")
    report["library_sha256"] = linked
    report.update(unit="ns per batch", rows=args.rows, batch=args.batch, seed=args.seed, page_size=args.page,
                  synchronous="FULL", cache_size=-2048, wal_autocheckpoint=1000, providers=providers, cases=results,
                  elapsed_ns="Prepare through finalise, including BEGIN and COMMIT for writes. Reopen includes open, "
                             "settings and close.",
                  connection_ns="Open through close, including any last-close checkpoint")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        for case in selected:
            journal = "wal" if case == "wal" else args.journal
            template = root / (journal + ".db")
            if not template.exists():
                seed_database(template, args.page, journal, args.rows)
            results[case] = benchmark(root, template, case, args, programs, providers)
    if SQLITE_ID not in providers.values():
        raise ValueError("include the C SQLite 3.55.0 driver as a reference")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
