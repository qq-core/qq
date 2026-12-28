"""Locate the durability fixtures and run instrumented SQLite probes."""

import os
from pathlib import Path
import subprocess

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
