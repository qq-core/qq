#!/usr/bin/env python3
"""Check an experimental pure-QQ B-tree reader/writer with independent SQLite files."""

import argparse
from contextlib import closing
from itertools import product
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile

from qqlite.durability.verified import compare_outputs, verified_drivers

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "bench/qqlite/engine"
SOURCE = ENGINE / "repack.qq"
ATTRS = ("page_size", "auto_vacuum", "encoding", "user_version", "application_id")
QUERY = "SELECT * FROM t {} ORDER BY k COLLATE NOCASE, id"


def observe(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        integrity = db.execute("PRAGMA integrity_check").fetchall()
        if integrity != [("ok",)]:
            raise ValueError(f"{path.name} integrity check failed: {integrity[:3]}")
        settings = tuple(db.execute("PRAGMA " + name).fetchone()[0] for name in ATTRS)
        schema = db.execute("SELECT * FROM sqlite_master ORDER BY rowid").fetchall()
        rows = db.execute(QUERY.format("NOT INDEXED")).fetchall()
        if db.execute(QUERY.format("INDEXED BY ix")).fetchall() != rows:
            raise ValueError(f"{path.name} index disagrees with table")
        return settings, schema, rows


def fixture(path, size, mode, encoding):
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"PRAGMA page_size={size}")
        db.execute(f"PRAGMA auto_vacuum={mode}")
        db.execute(f"PRAGMA encoding='{encoding}'")
        db.execute("PRAGMA default_cache_size=1234")
        db.execute("PRAGMA user_version=37")
        db.execute("PRAGMA application_id=178")
        db.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, k TEXT, value BLOB)")
        db.execute("CREATE INDEX ix ON t(k COLLATE NOCASE)")
        for i in range(-173, 372):
            key = None if i % 13 == 0 else ("Ómega", "alpha", "AlphA")[i % 3] * (1 + i * i % 73)
            db.execute("INSERT INTO t VALUES(?,?,?)", (i, key, bytes([i % 256]) * (i * i % 587)))
        for key in (-(1 << 63), (1 << 63) - 1):
            db.execute("INSERT INTO t VALUES(?, 'tail', zeroblob(?))", (key, size * 3 + 77))
        db.execute("DELETE FROM t WHERE id BETWEEN 10 AND 40")
        db.commit()
    observed = observe(path)
    if observed[0] != (size, mode, encoding, 37, 178):
        raise ValueError(f"unavailable SQLite settings: {observed[0]}")
    return observed


def freeblocks(commands, folder):
    path = folder / "free.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA page_size=512")
        db.execute("PRAGMA auto_vacuum=0")
        db.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, k TEXT, value BLOB)")
        db.execute("CREATE INDEX ix ON t(k COLLATE NOCASE)")
        db.executemany("INSERT INTO t VALUES(?, 'q', zeroblob(16))", [(i,) for i in range(1, 5)])
        db.execute("DELETE FROM t WHERE id=2")
        db.commit()
    expected = observe(path)
    original = path.read_bytes()
    off = 512 + int.from_bytes(original[513:515], "big")
    n = int.from_bytes(original[off + 2:off + 4], "big")
    if off <= 512 or n < 12 or off + n > 1024:
        raise ValueError("SQLite did not make the expected first freeblock")
    for gap in range(5):
        data = bytearray(original)
        nxt = off + 4 + gap
        data[519] += gap
        data[nxt:nxt + 2] = original[off:off + 2]
        data[nxt + 2:nxt + 4] = (n - gap - 4).to_bytes(2, "big")
        data[off:off + 2] = (nxt - 512).to_bytes(2, "big")
        data[off + 2:off + 4] = (4).to_bytes(2, "big")
        path.write_bytes(data)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            try:
                valid = db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            except sqlite3.DatabaseError as error:
                if "malformed" not in str(error):
                    raise
                valid = False
        if valid != (gap == 4):
            raise ValueError(f"unexpected SQLite freeblock verdict for gap {gap}")
        out = compare_outputs(commands, data, f"freeblock gap {gap}", 0 if valid else 3)
        if valid:
            path.write_bytes(out)
            if observe(path) != expected:
                raise ValueError("rows changed on freeblock repack")


def run(commands, folder):
    encodings = ("UTF-8", "UTF-16le", "UTF-16be")
    for size, mode, encoding in product((512, 4096, 65536), range(3), encodings):
        src = folder / f"{size}-{mode}-{encoding}.db"
        expected = fixture(src, size, mode, encoding)
        raw = src.read_bytes()
        out = compare_outputs(commands, raw, src.name, 0)
        if int.from_bytes(out[24:28], "big") != (int.from_bytes(raw[24:28], "big") + 1) & 0xFFFFFFFF:
            raise ValueError("the output change counter did not advance")
        if out[40:44] != raw[40:44] or out[48:52] != raw[48:52] or out[92:96] != out[24:28]:
            raise ValueError(f"schema cookie, cache size or version-valid-for mismatch on {src.name}")
        dst = folder / "output.db"
        dst.write_bytes(out)
        if observe(dst) != expected:
            raise ValueError(f"repack mismatch on {src.name}")
        with closing(sqlite3.connect(dst)) as db:
            db.execute("INSERT INTO t VALUES(14, 'post-write', X'0137')")
            db.commit()
        if len(observe(dst)[2]) != len(expected[2]) + 1:
            raise ValueError(f"lost an SQLite write after repacking {src.name}")
        compare_outputs(commands, raw[:-1], f"truncated {src.name}", 3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", default=str(ROOT / "bin/qq"))
    parser.add_argument("--target", default="native")
    parser.add_argument("--verify-output", action="store_true",
                        help="also verify and run the page oracle on the direct Linux targets in both profiles")
    parser.add_argument("--wasmtime", type=Path, help="add WASI development and release runs to --verify-output")
    args = parser.parse_args()
    qq = shutil.which(args.qq)
    if qq is None:
        parser.error(f"--qq must name an executable compiler: {args.qq}")
    qq = Path(qq).absolute()
    wasmtime = None
    if args.wasmtime is not None:
        if not args.verify_output:
            parser.error("--wasmtime requires --verify-output")
        wasmtime = args.wasmtime.resolve()
        if not wasmtime.is_file() or not os.access(wasmtime, os.X_OK):
            parser.error("--wasmtime must name an executable file")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        exe = folder / "repack"
        subprocess.run([qq, "build", "--release", "-t", args.target, "-o", exe, SOURCE],
                       env=settings, check=True, timeout=60)
        commands = [(args.target, (exe,))]
        if args.verify_output:
            for _, label, drivers in verified_drivers(qq, folder, settings, (SOURCE,), wasmtime=wasmtime):
                commands.append((label, (drivers["repack"],)))
        freeblocks(commands, folder)
        run(commands, folder)
    for label, _ in commands:
        print(f"PASS {label}, SQLite {sqlite3.sqlite_version}, "
              "27 page round trips, 27 truncated inputs, 5 freeblock layouts")


if __name__ == "__main__":
    main()
