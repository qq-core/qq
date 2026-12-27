"""Exercise native dynamic strings and owned buffers with SQLite providing the SQL callback host."""

import argparse
from pathlib import Path
import runpy
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
SQL = runpy.run_path(str(HERE.parents[1] / "conformance" / "run.py"))
# Only the client and adapter see these names. Keep SQLite's own calls to its string builder independent.
NAMES = (
    "malloc", "malloc64", "free", "realloc", "realloc64", "msize",
    "str_new", "str_append", "str_appendall", "str_appendchar", "str_reset", "str_truncate", "str_errcode",
    "str_length", "str_value", "str_finish", "str_free", "result_str", "stricmp", "strnicmp",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle", required=True, type=Path, help="SQLite 3.55.0 object or archive")
    parser.add_argument("--include", type=Path, help="sqlite3.h directory, defaults to the oracle directory")
    parser.add_argument("--qq", default="qq")
    parser.add_argument("--cc", default="cc")
    args = parser.parse_args()
    include = args.include or args.oracle.parent
    if SQL["SOURCE"] not in (include / "sqlite3.h").read_text(encoding="utf-8"):
        parser.error("expected SQLite 3.55.0 header")
    with tempfile.TemporaryDirectory(prefix="qqlite-strings-") as tmp:
        root = Path(tmp)
        SQL["build"](args, root / "version", args.oracle, oracle=True)
        lib = root / "builder.a"
        subprocess.run([args.qq, "build", "-t", "staticlib", "--release", f"--emit-header={root / 'builder.h'}",
                        "-o", lib, HERE / "builder.qq"], check=True)
        cc = [args.cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic", "-O2", "-I", root, "-I", include]
        libs = [args.oracle, "-lm", "-pthread", "-ldl"]
        names = [f"-Dsqlite3_{name}=native_{name}" for name in NAMES]
        native = [*names, HERE / "entry.c", HERE / "memory.c", lib]
        for label, parts in (("oracle", []), ("candidate", native)):
            app = root / label
            subprocess.run([*cc, HERE.parent / "builder.c", *parts, *libs, "-o", app], check=True)
            print(label, flush=True)
            subprocess.run([app], check=True, timeout=30)


if __name__ == "__main__":
    main()
