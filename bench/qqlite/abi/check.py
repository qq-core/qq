"""Compile each C client once and exercise it against the SQLite 3.55.0 oracle and another provider."""

import argparse
from pathlib import Path
import re
import runpy
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
SQL = HERE.parent / "conformance"
SOURCE = runpy.run_path(str(SQL / "run.py"))["SOURCE"]
CLIENTS = {p.stem: p for p in HERE.glob("*.c")}
CLIENTS["vtab"] = HERE.parent / "vtab" / "contract.c"

# Extension clients are selected explicitly because SQLite build options vary.
DEFAULT_CLIENTS = tuple(CLIENTS)
CLIENTS["fts5-query-token"] = HERE.parent / "ext" / "fts5" / "query_token.c"
CLIENTS["rtree-rowid"] = HERE.parent / "ext" / "rtree" / "rowid.c"
CLIENTS["busy-timeout"] = HERE / "timeout" / "contract.c"


def execute(*cmd, timeout=60):
    result = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"{Path(cmd[0]).name} exited {result.returncode}\n{detail}")
    return result.stdout


def functions(path):
    # Use only global text symbols. Darwin nm adds a leading underscore.
    output = execute("nm", "-g", path)
    names = set(re.findall(r"\bT\s+_?(sqlite3_\w+)$", output, re.MULTILINE))
    if not names:
        raise ValueError(f"no sqlite3 functions in {path}")
    return names


def check(args, root):
    if args.provider and args.oracle.samefile(args.provider):
        raise ValueError("use an independent provider or --check-oracle")
    include = args.include or args.oracle.parent
    if SOURCE not in (include / "sqlite3.h").read_text(encoding="utf-8"):
        raise ValueError(f"expected SQLite 3.55.0 header under {include}")
    cc = [args.cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic", "-I", include]
    if args.sanitize:
        cc += ["-g", "-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-fno-omit-frame-pointer"]
    libs = ["-lm", "-pthread", "-ldl"]
    version = root / "version"
    execute(*cc, "-DORACLE", SQL / "scan.c", args.oracle, *libs, "-o", version)
    release = execute(version).strip()
    if not release.startswith("3.55.0 ") or not release.endswith(SOURCE):
        raise ValueError(f"expected SQLite 3.55.0, got {release}")
    print(f"Oracle {release}", flush=True)
    if args.symbols:
        expected = functions(args.oracle)
        actual = functions(args.provider)
        missing = sorted(expected - actual)
        print(f"Exported functions {len(expected & actual)}/{len(expected)}")
        print("Missing", *missing)
    suites = sorted(set(args.client or DEFAULT_CLIENTS))
    failed = 0
    for name in suites:
        obj = root / f"{name}.o"
        execute(*cc, "-c", CLIENTS[name], "-o", obj)
        ref = root / "oracle"
        execute(*cc, obj, args.oracle, *libs, "-o", ref)
        expected = execute(ref, timeout=30)
        if args.provider:
            try:
                target = root / "candidate"
                execute(*cc, obj, args.provider, *libs, "-o", target)
                got = execute(target, timeout=30)
                if got != expected:
                    raise RuntimeError(f"expected {expected!r}, got {got!r}")
            except (RuntimeError, subprocess.TimeoutExpired) as error:
                print(f"FAIL {name} {error}", flush=True)
                failed += 1
                continue
        print(f"PASS {name}", flush=True)
    mode = "provider differential" if args.provider else "oracle"
    print(f"{mode} {len(suites) - failed}/{len(suites)} C clients")
    return int(failed != 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle", required=True, type=Path, help="SQLite 3.55.0 object or static archive")
    parser.add_argument("--include", type=Path, help="sqlite3.h directory, defaults to the oracle directory")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--provider", type=Path, help="candidate object or static archive")
    mode.add_argument("--check-oracle", action="store_true", help="check all selected clients on the oracle alone")
    parser.add_argument("--client", action="append", choices=sorted(CLIENTS), help="repeat to select multiple clients")
    parser.add_argument("--cc", default="cc")
    parser.add_argument("--symbols", action="store_true", help="also compare exported function names with nm")
    parser.add_argument("--sanitize", action="store_true", help="instrument clients and link sanitized archives")
    args = parser.parse_args()
    if args.symbols and not args.provider:
        parser.error("--symbols requires --provider")
    try:
        with tempfile.TemporaryDirectory(prefix="qqlite-abi-") as tmp:
            return check(args, Path(tmp))
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
