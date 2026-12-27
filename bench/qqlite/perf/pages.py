"""Compare checked in-memory repacks of closed SQLite B-trees. Each program is a release build of engine/repack.qq."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import random
import sqlite3
import subprocess
import sys
import tempfile
from time import perf_counter_ns

from common import arguments, measure, positive, setup

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from test_qqlite_pages import observe


# Page bytes, auto-vacuum, row count, key variation and typical blob size.
CASES = {
    "compact": (4096, 0, 20000, 16, 20),
    "wide": (4096, 0, 1900, 43, 1500),
    "overflow": (4096, 0, 96, 61, 31104),
    "pointer": (512, 1, 160, 731, 16320),
    "fragment": (4096, 2, 13500, 21, 85),
    "large": (65536, 0, 52, 17361, 71552),
}


def records(count, keys, size):
    rng = random.Random(0x14159)
    for i in range(count):
        rowid = -(1 << 63) if i == 0 else (1 << 63) - 1 if i == count - 1 else i + 1
        key = str(i * 719 % count).zfill(4) + "A" * rng.randrange(keys)
        yield rowid, key, rng.randbytes(rng.randrange(size // 2, size * 3 // 2))


def fixture(path, case):
    page, mode, count, keys, size = CASES[case]
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"PRAGMA page_size={page}")
        db.execute(f"PRAGMA auto_vacuum={mode}")
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA default_cache_size=1234")
        db.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, k TEXT, value BLOB)")
        db.execute("CREATE INDEX ix ON t(k COLLATE NOCASE)")
        db.executemany("INSERT INTO t VALUES(?,?,?)", records(count, keys, size))
        if case == "fragment":
            db.execute("DELETE FROM t WHERE id%11=7")
            db.execute("UPDATE t SET value=zeroblob(213) WHERE id%4=2")
        db.commit()
    original = observe(path)
    if original[0][:2] != (page, mode):
        raise ValueError(f"unavailable page settings for {case}")
    return original


def benchmark(folder, case, programs, rounds, repeats):
    source = folder / (case + ".db")
    original = fixture(source, case)
    raw = source.read_bytes()
    image = None

    def run(label, exe):
        nonlocal image
        start = perf_counter_ns()
        p = subprocess.run([exe, str(repeats)], input=raw, capture_output=True, timeout=120, check=True)
        wall = perf_counter_ns() - start
        if not p.stderr.strip().isdigit() or not 0 < int(p.stderr) <= wall:
            raise ValueError(f"{label} did not report valid repack time for {case}")
        if image is None:
            image = p.stdout
            dest = folder / (case + ".out")
            dest.write_bytes(image)
            if observe(dest) != original:
                raise ValueError(f"{label} changed SQLite results for {case}")
            change = int.from_bytes(raw[24:28], "big") + 1
            if int.from_bytes(image[24:28], "big") != change % (1 << 32):
                raise ValueError(f"{label} did not advance the change counter for {case}")
            if image[40:44] != raw[40:44] or image[48:52] != raw[48:52] or image[92:96] != image[24:28]:
                raise ValueError(f"{label} changed SQLite header fields for {case}")
        elif p.stdout != image:
            raise ValueError(f"{label} changed repacked bytes for {case}")
        # Wall time also covers startup, I/O, an untimed reference and comparisons.
        return dict(elapsed_ns=int(p.stderr) / repeats, batch_wall_ns=wall)

    results = measure(programs, rounds, run)
    return dict(input_bytes=len(raw), input_sha256=sha256(raw).hexdigest(), output_bytes=len(image),
                output_sha256=sha256(image).hexdigest(), programs=results)


def main():
    parser = arguments(__doc__)
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument("--repeat", type=positive, default=10, help="timed repacks per process")
    parser.add_argument("--keep", type=Path, help="save profile inputs and outputs in a new directory")
    args = parser.parse_args()
    programs, report = setup(args)
    report.update(unit="ns per repack", repeat=args.repeat)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        if args.keep:
            folder = args.keep.resolve()
            folder.mkdir()
        report["cases"] = {key: benchmark(folder, key, programs, args.rounds, args.repeat)
                           for key in dict.fromkeys(args.case or CASES)}
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
