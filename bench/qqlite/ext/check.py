"""Check native qq callbacks using SQLite 3.55.0 to supply the FTS5 and RTree indexes."""

import argparse
from pathlib import Path
import runpy
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
SOURCE = runpy.run_path(str(HERE.parent / "conformance" / "run.py"))["SOURCE"]
MODULES = {"fts5": "rank", "rtree": "geometry"}


def check(args, name, include):
    folder = HERE / name
    module = MODULES[name]
    with tempfile.TemporaryDirectory(prefix=f"qqlite-{name}-") as tmp:
        root = Path(tmp)
        lib = root / f"{module}.a"
        app = root / "compare"
        subprocess.run([args.qq, "build", "-t", "staticlib", "--release", f"--emit-header={root / (module + '.h')}",
                        "-o", lib, folder / f"{module}.qq"], check=True)
        subprocess.run([args.cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic", "-O2", "-I", root,
                        "-I", include, folder / f"{module}.c", folder / "compare.c", lib, args.oracle,
                        "-lm", "-pthread", "-ldl", "-o", app], check=True)
        subprocess.run([app], check=True, timeout=60)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle", required=True, type=Path, help="SQLite 3.55.0 object or archive")
    parser.add_argument("--include", type=Path, help="sqlite3.h directory, defaults to the oracle directory")
    parser.add_argument("--qq", default="qq")
    parser.add_argument("--cc", default="cc")
    parser.add_argument("-k", "--extension", choices=MODULES)
    args = parser.parse_args()
    include = args.include or args.oracle.parent
    if SOURCE not in (include / "sqlite3.h").read_text(encoding="utf-8"):
        parser.error("expected SQLite 3.55.0 header")
    for name in [args.extension] if args.extension else MODULES:
        check(args, name, include)


if __name__ == "__main__":
    main()
