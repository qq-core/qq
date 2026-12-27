"""Exercise SQLite's Linux byte locks with independent opens, processes and threads."""

from contextlib import closing, contextmanager
from pathlib import Path
import select
import signal
import sqlite3
import subprocess
import sys
import tempfile

TIMEOUT = 20


@contextmanager
def holder(exe, folder, mode="db", *, crash=False):
    with subprocess.Popen([exe, mode], cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        def send(cmd=b"", expected=b"."):
            if cmd:
                child.stdin.write(cmd)
                child.stdin.flush()
            if not select.select([child.stdout], [], [], TIMEOUT)[0]:
                raise TimeoutError(f"{mode} stalled on {cmd!r}")
            got = child.stdout.read(1)
            if got != expected:
                raise ValueError(f"{mode} {cmd!r} returned {got!r}, expected {expected!r}")

        try:
            send()
            yield send
            if crash:
                child.kill()
            else:
                child.stdin.write(b"q")
                child.stdin.flush()
            if child.wait(timeout=TIMEOUT) != (-signal.SIGKILL if crash else 0):
                raise ValueError(f"{mode} exited {child.returncode}")
        finally:
            if child.poll() is None:
                child.kill()


def blocked(db, statement, expected=sqlite3.SQLITE_BUSY):
    try:
        db.execute(statement).fetchall()
    except sqlite3.OperationalError as exc:
        code = exc.sqlite_errorcode
        if expected == sqlite3.SQLITE_BUSY:
            code &= 255
        if code == expected:
            return
        raise
    raise ValueError(f"expected SQLite contention on {statement}")


def rollback(exe, folder, db):
    db.execute("CREATE TABLE t(n INTEGER)")
    db.execute("INSERT INTO t VALUES(0)")
    with holder(exe, folder) as writer:
        db.execute("BEGIN IMMEDIATE")
        writer(b"w", b"1")
        writer(b"r", b"b")
        db.execute("UPDATE t SET n=n+1")
        blocked(db, "COMMIT")
        db.rollback()
        writer(b"w", b"0")
        writer(b"r")
        writer(b"w", b"0")  # Own locks are invisible to this descriptor.
        writer(b"c")  # Closing a different handle to the same inode must preserve RESERVED.
        blocked(db, "BEGIN IMMEDIATE")
        db.execute("BEGIN")
        db.execute("SELECT * FROM t").fetchall()
        writer(b"x", b"b")
        # PENDING excludes new readers even though an earlier reader can keep going.
        other = subprocess.run([exe, "db"], cwd=folder, input=b"q", capture_output=True, timeout=TIMEOUT)
        if other.returncode != 5 or other.stdout:
            raise ValueError("a new reader bypassed PENDING")
        db.execute("SELECT * FROM t").fetchall()
        db.rollback()
        writer(b"x")
        blocked(db, "SELECT * FROM t")
        writer(b"d")
        db.execute("BEGIN IMMEDIATE")
        db.rollback()
        writer(b"x")  # Hot journal upgrade skips RESERVED.
        blocked(db, "BEGIN IMMEDIATE")
    with holder(exe, folder, crash=True) as writer:
        writer(b"r")
        writer(b"x")
        blocked(db, "BEGIN IMMEDIATE")
    db.execute("UPDATE t SET n=n+1")


def wal(exe, folder, db):
    if db.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
        raise ValueError("WAL mode unavailable")
    db.execute("PRAGMA wal_autocheckpoint=0")
    db.execute("UPDATE t SET n=n+1")
    with holder(exe, folder, "shm") as lock:
        # Command high nibble selects shared, exclusive or unlock. Low nibble selects the lock slot.
        lock(b"H", b"b")  # SQLite holds a shared dead-man switch on byte 128.
        lock(b"8")
        db.execute("BEGIN IMMEDIATE")
        lock(b"@", b"b")
        db.rollback()
        lock(b"@")
        blocked(db, "BEGIN IMMEDIATE")
        lock(b"P")
        lock(b"A")
        if db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()[0] != 1:
            raise ValueError("checkpoint ignored lock byte 121")
        lock(b"Q")
        db.execute("BEGIN")
        db.execute("SELECT * FROM t").fetchall()
        lock(b"D", b"b")  # The first WAL snapshot occupies reader slot 1.
        db.rollback()
        lock(b"D")
        if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] != 1:
            raise ValueError("TRUNCATE ignored a live reader")
        lock(b"T")
        if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() != (0, 0, 0):
            raise ValueError("TRUNCATE failed after reader release")
    rows = db.execute("SELECT * FROM t").fetchall()
    if rows != [(2,)] or db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("lost a transaction or damaged the database")


def recovery_locks(exe, folder):
    """A fresh SQLite opener must wait for the OFD recovery lock."""
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        work = Path(tmp)
        database = work / "data"
        # Leave committed transactions in WAL without SQLite's close checkpoint.
        subprocess.run([sys.executable, "-c", """
import os, sqlite3, sys

db = sqlite3.connect(sys.argv[1])
if db.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
    raise ValueError("WAL mode unavailable")
db.execute("PRAGMA wal_autocheckpoint=0")
db.execute("CREATE TABLE t(n INTEGER)")
db.executemany("INSERT INTO t VALUES(?)", ((7,), (11,)))
db.commit()
os._exit(0)
""", str(database)], check=True, timeout=TIMEOUT)
        wal = work / "data-wal"
        before = wal.read_bytes()
        if len(before) <= 32:
            raise ValueError("orphaned WAL has no frames")
        with (work / "data-shm").open("r+b") as index:
            index.write(bytes(96))  # Clear both volatile copies of the index header.
        statement = "SELECT n FROM t ORDER BY n"
        with holder(exe, work), holder(exe, work, "shm") as lock:
            lock(b"8")  # Keep the shared-memory file active so SQLite reaches WAL recovery.
            lock(b"B")  # Recovery must acquire bytes 121 and 122 exclusively.
            with closing(sqlite3.connect(database, timeout=0)) as db:
                blocked(db, statement, sqlite3.SQLITE_BUSY_RECOVERY)
            if wal.read_bytes() != before:
                raise ValueError("refused WAL recovery changed the log")
            lock(b"R")
            with closing(sqlite3.connect(database, timeout=0)) as db:
                if db.execute(statement).fetchall() != [(7,), (11,)]:
                    raise ValueError("SQLite did not recover the committed WAL rows")
                if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("SQLite recovery damaged the database")


def contend(exe, folder):
    counters = [folder / name for name in ("counter", "counter-shm")]
    for counter in counters:
        counter.write_bytes(bytes(8))
    jobs = []
    try:
        for _ in range(4):
            jobs.append(subprocess.Popen([exe, "contend"], cwd=folder))
        for child in jobs:
            if child.wait(timeout=TIMEOUT):
                raise ValueError(f"worker exited {child.returncode}")
    finally:
        for child in jobs:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=TIMEOUT)
    for counter in counters:
        if counter.read_bytes() != (4 * 4 * 128).to_bytes(8, "little"):
            raise ValueError(f"{counter.name} lost updates")


def boundaries(exe, folder):
    import fcntl

    exclusive = fcntl.LOCK_EX | fcntl.LOCK_NB
    shared = fcntl.LOCK_SH | fcntl.LOCK_NB
    pending = 0x40000000
    with (folder / "data").open("r+b") as db, holder(exe, folder) as conn:
        conn(b"u")
        fcntl.lockf(db, exclusive, 1, pending + 511)
        conn(b"s", b"b")
        fcntl.lockf(db, exclusive, 1, pending)  # A refused reader must drop its transient lock.
        fcntl.lockf(db, fcntl.LOCK_UN, 512, pending)
        conn(b"s")
        conn(b"r")
        conn(b"x")
        fcntl.lockf(db, exclusive, 1, pending + 512)
    with (folder / "data-shm").open("w+b") as shm, holder(exe, folder, "shm") as lock:
        for slot in range(9):
            off = 120 + slot
            fcntl.lockf(shm, shared, 1, off)
            lock(bytes([48 + slot]))
            lock(bytes([64 + slot]), b"b")
            fcntl.lockf(shm, fcntl.LOCK_UN, 1, off)
            try:
                fcntl.lockf(shm, exclusive, 1, off)
            except BlockingIOError:
                pass
            else:
                raise ValueError(f"failed upgrade dropped reader on byte {off}")
            lock(bytes([80 + slot]))
            fcntl.lockf(shm, exclusive, 1, off)
            lock(bytes([48 + slot]), b"b")
            fcntl.lockf(shm, fcntl.LOCK_UN, 1, off)


def run(exe, folder):
    exe = Path(exe).resolve()
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        work = Path(tmp)
        with closing(sqlite3.connect(work / "data", isolation_level=None, timeout=0)) as db:
            rollback(exe, work, db)
            wal(exe, work, db)
        boundaries(exe, work)
        recovery_locks(exe, work)
        contend(exe, work)
