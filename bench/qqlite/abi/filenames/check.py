"""Link the filename client independently against native qq and SQLite 3.55.0."""

import argparse
from pathlib import Path
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle", type=Path, required=True, help="SQLite 3.55.0 object or archive")
    parser.add_argument("--include", type=Path, help="sqlite3.h directory, defaults to the oracle directory")
    parser.add_argument("--qq", default="qq")
    parser.add_argument("--cc", default="cc")
    parser.add_argument("--ar", default="ar")
    args = parser.parse_args()
    include = args.include or args.oracle.parent
    with tempfile.TemporaryDirectory(prefix="qqlite-filenames-") as tmp:
        root = Path(tmp)
        lib = root / "filenames.a"
        subprocess.run([args.qq, "build", "-t", "staticlib", "--release", f"--emit-header={root / 'names.h'}",
                        "-o", lib, HERE / "names.qq"], check=True)
        cc = [args.cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic", "-O2", "-I", root, "-I", include]
        for source in (HERE / "entry.c", HERE.parent / "strings" / "memory.c"):
            obj = root / f"{source.stem}.o"
            subprocess.run([*cc, "-c", source, "-o", obj], check=True)
            subprocess.run([args.ar, "rcs", lib, obj], check=True)
        subprocess.run([sys.executable, "-B", HERE.parent / "check.py", "--client", "filename", "--cc", args.cc,
                        "--oracle", args.oracle, "--include", include, "--provider", lib], check=True)


if __name__ == "__main__":
    main()
