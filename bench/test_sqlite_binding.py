#!/usr/bin/env python3
"""Exercise local and vendored SQLite clients through native and sanitised C11 builds."""

import argparse
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
import tomllib
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = "sqlite: commit and rollback passed, Ada=42, empty text, rows=2"

BOUNDARIES = (ROOT / "bench/fixtures/sqlite_boundaries.qq.in").read_text(encoding="utf-8")


def run(args, cwd, expected=0, env=None):
    proc = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=60)
    if proc.returncode != expected:
        lines = (proc.stdout + proc.stderr).splitlines()
        detail = lines[:6] + (["..."] if len(lines) > 12 else []) + lines[6:][-6:]
        command = " ".join(map(str, args[:4]))
        raise AssertionError(f"{command} returned {proc.returncode}\n" + "\n".join(detail))
    return proc


def pkg_config_flags(tool, mode, packages, cwd):
    output = subprocess.check_output([tool, mode, *packages], cwd=cwd, timeout=60)
    # pkgconf can escape each byte of a UTF-8 character.
    args = shlex.split(output.decode("utf-8", errors="surrogateescape"))
    return [arg.encode("utf-8", errors="surrogateescape").decode("utf-8") for arg in args]


def expect_rows(db, sql, expected):
    rows = db.execute(sql).fetchall()
    if rows != expected:
        raise AssertionError((sql, rows, expected))


def verify_database(project, storage):
    path = (project / "qq.sqlite").as_uri()
    with closing(sqlite3.connect(path + "?mode=ro", uri=True)) as db:
        expect_rows(db, "PRAGMA integrity_check", [("ok",)])
        expect_rows(db, "SELECT 1 FROM sqlite_master WHERE name IN ('qq_ref','qq_dup')", [])
        expect_rows(db, "SELECT name, amount FROM qq_item ORDER BY name", [("", 0), ("Ada", 42)])
        if storage:
            expect_rows(db, "SELECT * FROM qq_data", [(b"\x01\x00\xff\x7f", b"", -3.125, "after")])


def seed_maintenance(project):
    with closing(sqlite3.connect(project / "qq-maintenance.sqlite", isolation_level=None)) as db:
        for sql in (
            "PRAGMA page_size=4096",
            "PRAGMA auto_vacuum=INCREMENTAL",
            "CREATE TABLE marker(n INTEGER PRIMARY KEY)",
            "CREATE TABLE payload(data BLOB)",
            "INSERT INTO payload VALUES(zeroblob(65536))",
            "DELETE FROM payload",
        ):
            db.execute(sql)
        expect_rows(db, "PRAGMA auto_vacuum", [(2,)])
        pages, = db.execute("PRAGMA freelist_count").fetchone()
        if pages < 6:
            raise AssertionError(("too few free pages for two vacuum attempts", pages))
        return pages


def check_maintenance(project, pages):
    path = (project / "qq-maintenance.sqlite").as_uri()
    with closing(sqlite3.connect(path + "?mode=ro", uri=True)) as db:
        expect_rows(db, "PRAGMA integrity_check", [("ok",)])
        expect_rows(db, "PRAGMA freelist_count", [(pages - 3,)])
        expect_rows(db, "SELECT n FROM marker", [(1,)])


def check_private_handles(qq, project, env):
    probe = project / "src" / "probe.qq"
    blob = ('rows=sqlite.query(":memory:",sqlite.Command{sql="SELECT zeroblob(1)"}) !_: return 1\n'
            ' view=rows.blob(0,0) else return 2\n ')
    probes = [
        ('_=sqlite._connect(":memory:",2,0)', "E113"),
        ("_=sqlite._statement(0 as *byte,sqlite.Command{})", "E113"),
        ("_=sqlite._step(0 as *byte)", "E113"),
        ('rows=sqlite.query(":memory:",sqlite.Command{sql="SELECT 1"}) !_: return 1\n _=rows._cells.len', "E113"),
        ('rows=sqlite.query(":memory:",sqlite.Command{sql="SELECT \'x\'"}) !_: return 1\n'
         ' view=rows.text(0,0) else return 2\n drop_val(&rows)\n puts(view)', "E130"),
        ('rows=sqlite.query(":memory:",sqlite.Command{sql="SELECT \'x\'"}) !_: return 1\n'
         ' view=rows.text(0,0) else return 2\n rows.close()\n puts(view)', "E130"),
        (blob + "drop_val(&rows)\n _=view[0]", "E130"),
        (blob + "view[0]=7", "E114"),
    ]
    for body, code in probes:
        probe.write_text(f"import sqlite\nmain() int uses alloc io mem:\n {body}\n 0\n")
        rejected = run([qq, "check", "--dead", "src/probe.qq"], project, expected=1, env=env)
        output = rejected.stdout + rejected.stderr
        if code not in output:
            raise AssertionError((body, code, output))
    probe.unlink()


def make_client(path, dependency, source):
    (path / "src").mkdir(parents=True)
    (path / "qq.toml").write_text(
        'name = "client"\nversion = "0.1.0"\nentry = "src/main.qq"\n'
        f'[deps]\nsqlite = {dependency}\n'
        '[allow-unsafe]\nsqlite = ["trust", "mem", "extern"]\n'
    )
    (path / "src/main.qq").write_text(source)
    return path


def build_native(compiler, project, out, env):
    run([compiler, "build", "-t", "native", "-O2", "-o", out, "src/main.qq"], project, env=env)


def check_abi(cc, generated, sources, flags, project, expected):
    aliases = {symbol: name for name, symbol in re.findall(
        r'\b((?:qqx_|qq_ext)\d+)\([^\n;]*\)\s+QQ_SYM\("(\w+)"\);',
        generated.read_text(encoding="utf-8"),
    ) if symbol.startswith(("sqlite3_", "qq_sqlite_"))}
    required = {"qq_sqlite_open", "qq_sqlite_prepare", "sqlite3_busy_timeout", "sqlite3_step", "sqlite3_reset"}
    if len(aliases) != expected or not required <= aliases.keys():
        raise AssertionError((expected, aliases))
    checked = generated.with_suffix(".abi.c")
    checked.write_text(
        f'#include "{generated.name}"\n#include <sqlite3.h>\n'
        + "".join(f'#include {json.dumps(source.as_posix(), ensure_ascii=False)}\n' for source in sources)
        + "".join(
            f'_Static_assert(__builtin_types_compatible_p(__typeof__(&{name}), '
            f'__typeof__(&{symbol})), "{symbol} C signature");\n'
            for symbol, name in aliases.items()
        ), encoding="utf-8",
    )
    run([cc, "-std=c11", "-fsyntax-only", *flags, checked], project)


def check_template(qq, compilers, root, env):
    app = root / "visits"
    (app / "src").mkdir(parents=True)
    for file in ("qq.toml", "qq.lock", "src/main.qq"):
        shutil.copyfile(ROOT / "examples/sqlite_app" / file, app / file)
    run([qq, "sync", "--locked"], app, env=env)
    for tool, target in compilers:
        out = root / f"visits-{target}"
        build_native(tool, app, out, dict(env, QQ_CACHE=f"{out}.pkg", QQ_CACHE_DIR=f"{out}.obj", QQ_HOME=f"{out}.home"))
        for expected in ("1", "2"):
            result = run([out, f"O'Neil {target}"], root, env=env)
            if result.stdout.strip() != expected:
                raise AssertionError((target, expected, result.stdout))

        work = root / target
        with closing(sqlite3.connect(work / "visits.sqlite", isolation_level=None)) as db:
            # A pre-existing TEXT column can accept the write but cannot return an INTEGER.
            db.execute("CREATE TABLE visits(name TEXT PRIMARY KEY, total TEXT)")
            db.execute("INSERT INTO visits VALUES ('Ada','41')")
            run([out, "Ada"], work, expected=1, env=env)
            expect_rows(db, "SELECT total FROM visits", [("41",)])
            db.execute("DROP TABLE visits")
            db.execute("CREATE TABLE visits(name TEXT PRIMARY KEY, total INTEGER)")
            # INTEGER affinity still allows nonnumeric text and blobs. Addition would coerce them.
            for value in ("unknown", b"41"):
                db.execute("INSERT INTO visits VALUES ('Ada',?)", (value,))
                run([out, "Ada"], work, expected=1, env=env)
                expect_rows(db, "SELECT total FROM visits", [(value,)])
                db.execute("DELETE FROM visits")
            db.execute("INSERT INTO visits VALUES ('Ada',41)")
            db.execute("CREATE TRIGGER skip BEFORE UPDATE ON visits BEGIN SELECT RAISE(IGNORE); END")
            run([out, "Ada"], work, expected=1, env=env)
            expect_rows(db, "SELECT total FROM visits", [(41,)])


def check_vendored(qq, compilers, package, version, env):
    root = package.parent
    registry = root / "registry"
    (registry / "index").mkdir(parents=True)
    (registry / "index/sqlite.toml").write_text(
        f'[[version]]\nnum = "{version}"\nsource = "dir:sqlite"\ndeps = []\n'
    )
    source = (package / "README.md").read_text().split("```qq\n", 1)[1].split("```", 1)[0]
    client = make_client(root / "offline", json.dumps(version), source)
    package.rename(registry / "sqlite")
    config = dict(env, QQ_REGISTRY=registry.as_uri())
    run([qq, "sync"], client, env=config)
    run([qq, "vendor"], client, env=config)
    registry.rename(root / "unavailable")
    # Each compiler must get the source and native link settings from vendor alone.
    for compiler, target in compilers:
        cold = dict(config, QQ_CACHE=str(root / f"cache-{target}"), QQ_CACHE_DIR=str(root / f"checks-{target}"))
        out = root / f"vendored-{target}"
        build_native(compiler, client, out, cold)
        result = run([out], root / target, env=cold)
        if result.stdout.strip() != "42":
            raise AssertionError(result.stdout)


def check_cutover(compilers, env):
    sources = [ROOT / "examples/sqlite/src" / name for name in ("lib.qq", "main.qq")]
    for compiler, _ in compilers:
        for source in sources:
            run([compiler, "check", "--no-cache", "--safety-cfg-cutover", source], ROOT, env=env)


def check(qq: Path, seed: Path | None = None, cc: str | None = None):
    pkg_config = shutil.which("pkg-config") or shutil.which("pkgconf")
    cc = cc or shutil.which("cc") or shutil.which("clang")
    if not pkg_config or not cc:
        print("SKIP SQLite binding test requires pkg-config and a C compiler")
        return False
    if subprocess.run([pkg_config, "--exists", "sqlite3"], check=False).returncode:
        print("SKIP SQLite binding test requires the sqlite3 pkg-config package")
        return False
    with tempfile.TemporaryDirectory(prefix="qq-sqlite-") as tmp:
        root = Path(tmp).resolve()
        package = root / "sqlite"
        shutil.copytree(ROOT / "examples" / "sqlite", package)
        client = make_client(root / "client", '{ path = "../sqlite" }', BOUNDARIES)
        env = dict(
            os.environ,
            QQ_HOME=str(root / "home"),
            QQ_CACHE=str(root / "cache"),
            QQ_CACHE_DIR=str(root / "checks"),
            QQ_STD=os.environ.get("QQ_STD", str(ROOT / "std")),
        )
        manifest = tomllib.loads((package / "qq.toml").read_text())
        link = manifest["link"]
        packages = link["pkg_config"]
        if packages != ["sqlite3"] or link["pkg_config_headers"] != packages:
            raise AssertionError(link)
        sources = [package / path for path in link["c_sources"]]
        cflags = pkg_config_flags(pkg_config, "--cflags", packages, package)
        libs = pkg_config_flags(pkg_config, "--libs", packages, package)
        run([qq, "sync"], client, env=env)
        verified = run([qq, "pkg-verify", "--json"], client, env=env)
        if json.loads(verified.stdout) != {"ok": True, "n": 1}:
            raise AssertionError(verified.stdout)
        run([qq, "check", "--dead", "--warn-leaks", "src/main.qq"], client, env=env)
        safety = json.loads(run([qq, "safety", "--json", "src/main.qq"], client, env=env).stdout)
        clean = ("root_extern", "root_unsafe_blocks", "root_uses_mem", "ownership_errors", "possible_leaks")
        if not safety["ok"] or safety["extern"] != 20 or any(safety[key] != 0 for key in clean):
            raise AssertionError(safety)
        native, = safety["native_link"]
        if native["package"] != "sqlite" or native["c_sources"] != link["c_sources"]:
            raise AssertionError(native)
        san_env = dict(env, ASAN_OPTIONS="detect_leaks=1:halt_on_error=1", UBSAN_OPTIONS="halt_on_error=1")
        compilers = [(qq, "native")]
        if seed:
            compilers.append((seed, "seed"))
        for compiler, _ in compilers:
            check_private_handles(compiler, client, env)
        check_cutover(compilers, env)
        for name, project in (("demo", package), ("boundaries", client)):
            builds = {}
            for compiler, target in compilers:
                out = root / f"{name}-{target}"
                build_native(compiler, project, out, env)
                builds[target] = (out, env)
                c_src = out.with_suffix(".c")
                run([compiler, "build", "-t", "c11", "-o", c_src, "src/main.qq"], project, env=env)
                if name == "boundaries":
                    check_abi(cc, c_src, sources, cflags, project, safety["extern"])
                sanitized = f"{target}-sanitized"
                san = root / f"{name}-{sanitized}"
                run([
                    cc, "-std=c11", "-O1", "-g", "-fno-strict-aliasing",
                    "-ffp-contract=off", "-Werror", "-Wno-unused-variable",
                    "-Wno-unused-function", "-fsanitize=address,undefined",
                    "-fno-omit-frame-pointer", *cflags, c_src, *sources, "-pthread", "-lm",
                    *libs, "-o", san,
                ], project)
                builds[sanitized] = (san, san_env)
            for target, (executable, config) in builds.items():
                workdir = root / target
                workdir.mkdir(exist_ok=True)
                if name == "boundaries":
                    free_pages = seed_maintenance(workdir)
                result = run([executable], workdir, env=config)
                if name == "demo":
                    if EXPECTED not in result.stdout:
                        raise AssertionError(result.stdout)
                    path = workdir / "qq.sqlite"
                    before = path.read_bytes()
                    run([executable], workdir, expected=7, env=config)
                    if path.read_bytes() != before:
                        raise AssertionError("the second run changed an existing database")
                else:
                    if (workdir / "attached.sqlite").exists():
                        raise AssertionError("unexpected attached database")
                    check_maintenance(workdir, free_pages)
                    check_lock_wait(executable, workdir, config)
                verify_database(workdir, name == "boundaries")
        check_template(qq, compilers, root, env)
        check_vendored(qq, compilers, package, manifest["version"], env)
    return True


def check_lock_wait(executable, cwd, env):
    def attempt(mode, expected, minimum=0, setting="wait"):
        result = run([executable, mode, setting], cwd, env=env)
        outcome, elapsed = result.stdout.split()
        if outcome != expected or int(elapsed) < minimum:
            raise AssertionError((mode, setting, result.stdout, expected, minimum))

    with closing(sqlite3.connect(cwd / "qq-lock.sqlite")) as db:
        expect_rows(db, "PRAGMA journal_mode=DELETE", [("delete",)])
        db.execute("CREATE TABLE attempts(n INTEGER)")
        db.execute("BEGIN IMMEDIATE")
        attempt("write", "step_failed", setting="zero")
        attempt("write", "step_failed", minimum=100)
        db.rollback()

        db.execute("BEGIN")
        # BEGIN is deferred. The first read holds the shared lock that blocks COMMIT.
        expect_rows(db, "SELECT count(*) FROM attempts", [(0,)])
        attempt("write", "commit_failed", minimum=100)
        attempt("write_read", "commit_failed", minimum=100)
        db.rollback()

        db.execute("BEGIN EXCLUSIVE")
        attempt("read", "prepare_failed", minimum=100)
        db.rollback()

        expect_rows(db, "SELECT count(*) FROM attempts", [(0,)])
        attempt("write", "ok")
        attempt("read", "ok", setting="max")
        expect_rows(db, "SELECT n FROM attempts", [(1,)])
        attempt("write", "bad_args", setting="overflow")
        attempt("write_read", "bad_args", setting="overflow")
        attempt("read", "bad_args", setting="overflow")
        if (cwd / "not-created.sqlite").exists():
            raise AssertionError("an invalid timeout created a database")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--seed", type=Path, help="also build and run with the Stage 0 compiler")
    parser.add_argument("--cc", help="C compiler for the exact signatures and sanitizer checks")
    args = parser.parse_args()
    if check(args.qq.resolve(), args.seed.resolve() if args.seed else None, args.cc):
        print("PASS SQLite demo, local client, exact C11 signatures, sanitizers and offline vendored client")
