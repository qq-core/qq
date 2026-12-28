"""Build a QQ durability probe or run an instrumented binary against the requested SQLite library."""

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def run_fault(args, library, spec, target=None, **options):
    # The loader splits LD_PRELOAD on spaces and colons. Use a local name
    # while passing the executable and database paths in absolute form.
    settings = dict(os.environ, LD_PRELOAD=f"./{library.name}", QQLITE_FAULT=spec)
    settings.pop("QQLITE_FAULT_FILE", None)
    if target is not None:
        settings["QQLITE_FAULT_FILE"] = str(target.resolve())
    return subprocess.run([Path(p).absolute() for p in args[:2]] + args[2:],
                          cwd=library.parent.resolve(), env=settings, **options)


@contextmanager
def probe(name, description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--qq", default=str(ROOT / "bin/qq"))
    parser.add_argument("--target", default="native")
    parser.add_argument("--exe", type=Path, help="test a prebuilt driver")
    parser.add_argument("--expect-sqlite", help="require a specific linked SQLite version")
    args = parser.parse_args()
    if args.expect_sqlite and args.expect_sqlite != sqlite3.sqlite_version:
        raise ValueError(f"expected SQLite {args.expect_sqlite}, found {sqlite3.sqlite_version}")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        exe = args.exe.resolve() if args.exe else folder / name
        if not args.exe:
            subprocess.run([args.qq, "build", "--release", "-t", args.target, "-o", exe, HERE / (name + ".qq")],
                           env=dict(os.environ, QQ_STD=str(ROOT / "std")), check=True, timeout=120)
        yield exe, folder, exe.name if args.exe else args.target
