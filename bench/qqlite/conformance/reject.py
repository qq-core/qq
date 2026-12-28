"""Compare typed rows, the failing SQL statement, result code and diagnostic with SQLite 3.55.0."""

import argparse
from pathlib import Path
import re
import tempfile

import run


TABLE = "CREATE TABLE t(x INTEGER PRIMARY KEY, y TEXT UNIQUE)"
ONE = "INSERT INTO t VALUES(1,'a')"

# Each setup must succeed. Only the last statement can fail.
CASES = {
    "cte.cycle": ("WITH a AS (SELECT * FROM a) SELECT * FROM a",),
    "cte.duplicate": ("WITH a AS (SELECT 1), a AS (SELECT 2) SELECT * FROM a",),
    "cte.arity": ("WITH a(x,y) AS (VALUES(1)) SELECT * FROM a",),
    "cte.multiple": ("WITH RECURSIVE a(x) AS (SELECT 1 UNION ALL SELECT b.x FROM a b,a c) SELECT * FROM a",),
    "window.missing": ("SELECT row_number() OVER w",),
    "window.where": ("SELECT 1 WHERE row_number() OVER ()=1",),
    "window.frame": ("SELECT sum(1) OVER (ROWS BETWEEN 1 FOLLOWING AND CURRENT ROW)",),
    "window.range": ("SELECT avg(1) OVER (ORDER BY 1,2 RANGE 1 PRECEDING)",),
    "window.offset": ("SELECT sum(1) OVER (ROWS -1 PRECEDING)",),
    "trigger.target": ("CREATE TRIGGER bad AFTER INSERT ON absent BEGIN SELECT 1; END",),
    "trigger.raise": ("SELECT raise(ABORT,'stop')",),
    "trigger.abort": (
        TABLE, "CREATE TRIGGER stop BEFORE INSERT ON t BEGIN SELECT raise(ABORT,'stopped'); END", ONE,
    ),
    "view.circular": ("CREATE VIEW v AS SELECT * FROM v", "SELECT * FROM v"),
    "view.readonly": (TABLE, "CREATE VIEW v AS SELECT * FROM t", "DELETE FROM v"),
    "upsert.target": (TABLE, "INSERT INTO t VALUES(2,'b') ON CONFLICT(lower(y)) DO NOTHING"),
    "upsert.update": (
        TABLE, ONE, "INSERT INTO t VALUES(2,'b')",
        "INSERT INTO t VALUES(1,'b') ON CONFLICT(x) DO UPDATE SET y=excluded.y RETURNING x",
    ),
    "returning.scope": (TABLE, "INSERT INTO t VALUES(1,'a') RETURNING excluded.y"),
    "generated.write": ("CREATE TABLE g(a, b AS (a+1))", "INSERT INTO g(a,b) VALUES(1,2)"),
    "generated.cycle": ("CREATE TABLE g(a,b AS (c),c AS (b))",),
    "generated.function": ("CREATE TABLE g(a,b AS (random()))",),
    "collation.unknown": ("SELECT 'a' COLLATE missing = 'A'",),
    "strict.integer": ("CREATE TABLE s(a INTEGER) STRICT", "INSERT INTO s VALUES('1.5')"),
    "strict.type": ("CREATE TABLE s(a BOOLEAN) STRICT",),
    "constraint.unique": (TABLE, ONE, "INSERT INTO t VALUES(2,'a')"),
    "constraint.notnull": ("CREATE TABLE s(x NOT NULL)", "INSERT INTO s VALUES(NULL)"),
    "constraint.check": ("CREATE TABLE s(x CONSTRAINT positive CHECK(x>0))", "INSERT INTO s VALUES(0)"),
    "constraint.foreign": (
        "PRAGMA foreign_keys=ON", "CREATE TABLE p(x PRIMARY KEY)",
        "CREATE TABLE c(x REFERENCES p)", "INSERT INTO c VALUES(1)",
    ),
    "coercion.overflow": ("SELECT abs(-9223372036854775808)",),
    "coercion.partial": (
        "CREATE TABLE t(v)", "INSERT INTO t VALUES(-9223372036854775808) RETURNING rowid",
        "SELECT 1,2 UNION ALL SELECT 2,abs(v) FROM t",
    ),
    "coercion.like": ("SELECT 't' LIKE 't' ESCAPE 'ab'",),
    "coercion.sum": ("WITH x(i) AS (VALUES(9223372036854775807),(1)) SELECT sum(i) FROM x",),
    "subquery.width": ("SELECT (SELECT 1,2)",),
    "subquery.in": ("SELECT (1,2) IN (SELECT 1)",),
    "subquery.ambiguous": (TABLE, "SELECT y FROM t a JOIN t b ON a.x=b.x"),
    "savepoint.missing": ("SAVEPOINT a", "RELEASE b"),
    "savepoint.outer": ("SAVEPOINT a", "SAVEPOINT b", "ROLLBACK TO a", "RELEASE b"),
    "savepoint.commit": ("BEGIN", "BEGIN IMMEDIATE"),
    "json.path": ("SELECT json_extract('[1]','$[')",),
    "json.document": ("SELECT json_extract('{','$.x')",),
    "json.label": ("SELECT json_object(1,'x')",),
    "json.flags": ("SELECT json_valid('{}',0)",),
    "jsonb.truncated": ("SELECT json(x'3b133113')",),
    "fts5.query": ("CREATE VIRTUAL TABLE f USING fts5(x)", "SELECT rowid FROM f WHERE f MATCH 'x AND'"),
    "rtree.bounds": ("CREATE VIRTUAL TABLE r USING rtree(id,lo,hi)", "INSERT INTO r VALUES(1,2,1)"),
    "syntax.incomplete": ("SELECT 1 +",),
    "syntax.parameter": ("SELECT ?0",),
    "syntax.function": ("SELECT abs(1,2)",),
    "syntax.constant": ("SELECT 0x10000000000000000",),
    "syntax.union": ("SELECT 1 UNION SELECT 2,3",),
}

DIAGNOSTIC = re.compile(r"exit 1 SQLite (\d+) (.+)", re.DOTALL)


def observe(exe, sql, *, reverse=False):
    done, pending, error = run.observe(exe, sql, reverse=reverse)
    rows = [result for result, _ in done] + [pending]
    match = DIAGNOSTIC.fullmatch(error or "")
    if not match:
        return len(done), None, rows, error or "accepted"
    return len(done), int(match[1]), rows, match[2]


def check(args, root):
    reference = root / "oracle"
    run.build(args, reference, args.oracle, oracle=True)
    candidate = args.runner
    if args.provider:
        if args.oracle.samefile(args.provider):
            raise ValueError("use --check-oracle to verify the reference")
        candidate = root / "provider"
        run.build(args, candidate, args.provider)

    count = status = rows = wording = 0
    for name, sql in CASES.items():
        if args.filter and not any(name.startswith(p) for p in args.filter):
            continue
        want = observe(reference, sql)
        if want[0] != len(sql) - 1 or not want[1]:
            raise ValueError(f"invalid reference case {name} {want!r}")
        got = observe(reference if args.check_oracle else candidate, sql, reverse=args.check_oracle)
        count += 1
        if got == want:
            continue
        if got[:2] != want[:2]:
            status += 1
            reason = "statement or status"
        elif got[2] != want[2]:
            rows += 1
            reason = "rows"
        else:
            wording += 1
            reason = "diagnostic"
        print(f"FAIL {name} {reason}, expected {want!r}, got {got!r}")
        print(";\n".join(sql) + ";", flush=True)
    if not count:
        raise ValueError("no matching SQL cases")
    print(f"{count-status}/{count} rejection points and codes match, "
          f"{rows} row differences, {wording} additional wording differences")
    return int(status + rows + wording != 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle", type=Path, required=True)
    parser.add_argument("--include", type=Path)
    parser.add_argument("--cc", default="cc")
    parser.add_argument("-k", "--filter", action="append", help="repeatable case prefix")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--provider", type=Path)
    mode.add_argument("--runner", type=Path)
    mode.add_argument("--check-oracle", action="store_true")
    with tempfile.TemporaryDirectory(prefix="qqlite-errors-") as tmp:
        return check(parser.parse_args(), Path(tmp))


if __name__ == "__main__":
    raise SystemExit(main())
