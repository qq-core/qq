"""Build the native SQL completion archive for abi/check.py --client completion."""

import argparse
from pathlib import Path
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--include", required=True, type=Path, help="SQLite 3.55 header directory")
    parser.add_argument("--qq", default="qq")
    parser.add_argument("--cc", default="cc")
    parser.add_argument("--ar", default="ar")
    parser.add_argument("-o", "--output", type=Path, required=True)
    args = parser.parse_args()
    if not (args.include / "sqlite3.h").is_file():
        parser.error("missing sqlite3.h under --include")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.resolve().parent) as tmp:
        root = Path(tmp)
        archive = root / "libcomplete.a"
        entry = root / "entry.o"
        subprocess.run([args.qq, "build", "-t", "staticlib", "--release", f"--emit-header={root / 'qqlite.h'}",
                        "-o", archive, HERE / "completion.qq"], check=True)
        subprocess.run([args.cc, "-Wall", "-Wextra", "-Werror", "-pedantic", "-std=c11", "-O2", "-fPIC",
                        "-I", root, "-I", args.include, "-c", HERE / "entry.c", "-o", entry], check=True)
        subprocess.run([args.ar, "rcs", archive, entry], check=True)
        archive.replace(args.output)


if __name__ == "__main__":
    main()
