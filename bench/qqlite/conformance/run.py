"""Compare typed results against SQLite 3.55.0 from an independently built object or archive."""

import argparse
from itertools import zip_longest
import math
from pathlib import Path
import re
import runpy
import struct
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
SOURCE = "c63252be05c68d554991a6c822b67595ea358916c16f2c27d1c611000e56a985"
CELL = re.compile(r"n|i-?\d+|r[0-9a-f]{16}|[bt](?:[0-9a-f]{2})*")
FAILURE = re.compile(r"!(prepare|step|finalize) ([1-9][0-9]*)")


def cases():
    seen = set()
    for path in [HERE / "cases.py", *sorted(HERE.parent.glob("ext/*/cases.py"))]:
        for name, sql in runpy.run_path(str(path))["CASES"].items():
            if name in seen or not sql or not isinstance(sql, tuple) or not all(map(str.strip, sql)):
                raise ValueError(f"invalid or duplicate case {name} in {path}")
            seen.add(name)
            yield name, sql


def build(args, output, lib, *, oracle=False):
    include = args.include or args.oracle.parent
    cmd = [args.cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", include]
    if oracle:
        cmd.append("-DORACLE")
    subprocess.run([*cmd, HERE / "scan.c", lib, "-lm", "-pthread", "-ldl", "-o", output], check=True)
    if oracle:
        version = subprocess.check_output([output], text=True).strip()
        print("SQLite oracle", version, flush=True)
        if not version.startswith("3.55.0 ") or not version.endswith(SOURCE):
            raise ValueError("reference must be the SQLite 3.55.0 release")


def observe(binary, sql, *, recover=False, reverse=False):
    """Return completed statements, rows from the unfinished statement and any runner error."""
    options = ["--recover"] if recover else []
    if reverse:
        options += ["PRAGMA reverse_unordered_selects=ON", "PRAGMA reverse_unordered_selects"]
    try:
        result = subprocess.run([binary, *options, *sql], capture_output=True, timeout=15)
    except subprocess.TimeoutExpired:
        return [], [], "timeout"
    lines = result.stdout.decode("ascii", "replace").splitlines()
    if reverse:
        if lines[:3] != [".", "i1", "."]:
            raise ValueError(f"could not enable reverse scans, got {lines[:3]!r}")
        lines = lines[3:]
    groups = []
    rows = []
    for line in lines:
        failure = FAILURE.fullmatch(line) if recover else None
        if line == "." or failure:
            status = (failure[1], int(failure[2]) & 255) if failure else None
            groups.append((rows, status))
            rows = []
        else:
            fields = line.split(" ")
            if not all(CELL.fullmatch(v) for v in fields):
                return groups, rows, f"malformed row {line!r}"
            rows.append(fields)
    if result.returncode:
        detail = result.stderr.decode("utf-8", "replace").strip()
        return groups, rows, f"exit {result.returncode} {detail}"
    if rows or len(groups) != len(sql):
        return groups, rows, f"invalid framing, expected {len(sql)} statement terminators, got {len(groups)}"
    if recover and result.stderr:
        return groups, rows, f"unexpected stderr {result.stderr.decode('utf-8', 'replace').strip()!r}"
    return groups, rows, None


def matches(a, b, rank):
    if a == b:
        return True
    if rank and a.startswith("r") and b.startswith("r"):
        x, y = (struct.unpack(">d", bytes.fromhex(v[1:]))[0] for v in (a, b))
        return math.isclose(x, y, rel_tol=1e-13)
    return False


def compare(name, expected, actual):
    for i, ((left, want_status), (right, got_status)) in enumerate(zip(expected, actual)):
        if want_status != got_status:
            return i, f"expected error {want_status!r}, got {got_status!r}"
        for j, (a, b) in enumerate(zip_longest(left, right), 1):
            if a is None or b is None or len(a) != len(b):
                return i, f"row {j} expected {a!r}, got {b!r}"
            for k, (x, y) in enumerate(zip(a, b), 1):
                if not matches(x, y, name.startswith("fts5.")):
                    return i, f"row {j} column {k} expected {x!r}, got {y!r}"
    return None


def check_split(binary, name, sql):
    # Stress empty statements, delimiters in comments and a parameter spelling outside SQL tokens.
    marker = " -- ; ?1\n /*;:x*/ ; ; "
    script = "".join(marker + text + ";" for text in sql) + " -- trailing ;\n"
    want = "".join("0\t" + text + "\0" for text in sql).encode()
    got = subprocess.run([binary], input=script.encode(), stdout=subprocess.PIPE, check=True, timeout=15)
    if got.stdout != want:
        raise ValueError(f"{name} statement boundaries differ, expected {want!r}, got {got.stdout!r}")


def check(args, root):
    if args.provider and args.oracle.samefile(args.provider):
        raise ValueError("use an independent provider or --check-oracle")
    ref = root / "reference"
    build(args, ref, args.oracle, oracle=True)
    target = args.runner
    if args.provider:
        target = root / "candidate"
        build(args, target, args.provider)
    total = failures = statements = rows = cells = 0
    selected = (runpy.run_path(str(HERE / "recovery.py"))["CASES"].items() if args.recover
                else ((name, (sql, ())) for name, sql in cases()))
    for name, (sql, expected_errors) in selected:
        if args.filter and not any(name.startswith(p) for p in args.filter):
            continue
        total += 1
        expected, _, error = observe(ref, sql, recover=args.recover)
        if error:
            raise RuntimeError(f"reference failed {name} statement {len(expected)+1} {error}")
        errors = tuple((i, *status) for i, (_, status) in enumerate(expected, 1) if status)
        if errors != expected_errors:
            raise ValueError(f"unexpected reference errors for {name}, expected {expected_errors!r}, got {errors!r}")
        if args.split:
            check_split(args.split, name, sql)
        statements += len(sql)
        rows += sum(len(result) for result, _ in expected)
        cells += sum(len(row) for result, _ in expected for row in result)
        actual, _, error = observe(ref if args.check_oracle else target, sql,
                                   recover=args.recover, reverse=args.check_oracle)
        problem = compare(name, expected, actual)
        if problem or error:
            failures += 1
            i, detail = problem or (min(len(actual), len(sql)-1), error)
            print(f"FAIL {name} statement {i+1} {detail}")
            print(";\n".join(sql[:i+1]) + ";", flush=True)
    if not total:
        raise ValueError("no matching SQL cases")
    if args.split:
        print(f"qqlite split {statements} statements")
    mode = "SQLite reversed scans" if args.check_oracle else "provider differential"
    if args.recover:
        mode += " after errors"
    print(f"{mode} {total-failures}/{total} cases, reference {statements} statements, {rows} rows, {cells} cells")
    return int(failures > 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle", type=Path, required=True, help="SQLite object or library with FTS5 and RTree")
    parser.add_argument("--include", type=Path, help="directory containing sqlite3.h, defaults to the oracle directory")
    parser.add_argument("--cc", default="cc")
    parser.add_argument("--split", type=Path, help="also verify the qqlite sql_split executable")
    parser.add_argument("-k", "--filter", action="append", help="repeatable case prefix")
    parser.add_argument("--recover", action="store_true", help="use cases that continue after SQL errors")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--provider", type=Path, help="independent candidate library implementing sqlite3_*")
    mode.add_argument("--runner", type=Path, help="native query runner using scan.c output framing")
    mode.add_argument("--check-oracle", action="store_true", help="check test determinism under reversed SQLite scans")
    with tempfile.TemporaryDirectory(prefix="qqlite-") as tmp:
        return check(parser.parse_args(), Path(tmp))


if __name__ == "__main__":
    raise SystemExit(main())
