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

BOUNDARIES = r'''import sqlite
import std/io
import std/math
import std/os

const _PATH="qq.sqlite"

_error(path str,cmd sqlite.Command) str uses alloc io:
 _=sqlite.query(path,cmd) catch {
  bad_path: return "bad_path"
  open_failed: return "open_failed"
  bad_sql: return "bad_sql"
  prepare_failed: return "prepare_failed"
  bad_args: return "bad_args"
  bad_text: return "bad_text"
  step_failed: return "step_failed"
  wrong_mode: return "wrong_mode"
  _: return "other"
 }
 "success"

_reject(sql str) str uses alloc io: _error(_PATH,sqlite.Command{=sql})

_control(sql str) bool uses alloc io:
 writes=[sqlite.Command{sql="UPDATE qq_item SET amount=-1"},sqlite.Command{=sql}]
 sqlite.transaction(_PATH,writes) !wrong_mode: return true !_: return false
 false

_process_pragma(name,value str) bool uses alloc io:
 use getter=f"PRAGMA {name}"
 read=sqlite.Command{sql=getter.as_str()}
 // Some SQLite builds omit individual pragmas.
 before=sqlite.query(_PATH,read) !wrong_mode: return true !_: return false
 defer: before.close()
 for i..2:
  use setter=if i==0: f"PRAGMA main.{name}={value}" else: f"PRAGMA {name}({value})"
  if i==0:
   if _reject(setter.as_str())!="wrong_mode": return false
  elif !_control(setter.as_str()): return false
  after=sqlite.query(_PATH,read) !_: return false
  defer: after.close()
  if after.len()!=before.len()||after.text(0,0)!=before.text(0,0): return false
  if after.integer(0,0)!=before.integer(0,0): return false
 true

_deferred() bool uses alloc io:
 writes=[
  sqlite.Command{sql="UPDATE qq_item SET amount=13"},
  sqlite.Command{sql="CREATE TABLE qq_ref(name TEXT REFERENCES qq_item(name) DEFERRABLE INITIALLY DEFERRED)"},
  sqlite.Command{sql="INSERT INTO qq_ref VALUES ('missing')"}
 ]
 sqlite.transaction(_PATH,writes) !commit_failed: return true !_: return false
 false

_bad_path(path str) bool uses alloc io:
 writes=[sqlite.Command{sql="CREATE TABLE t(id INTEGER)"}]
 sqlite.transaction(path,writes) !bad_path: return true !_: return false
 false

_update_storage() bool uses alloc io:
 changes=[sqlite.Command{sql="UPDATE qq_data SET label='after',raw=X'0100FF7F'"}]
 sqlite.transaction(_PATH,changes) !_: return false
 rows=sqlite.query(_PATH,sqlite.Command{sql="SELECT label,raw FROM qq_data"}) !_: return false
 defer: rows.close()
 raw=rows.blob(0,1) else return false
 rows.text(0,0)=="after"&&raw as str=="\x01\x00\xff\x7f"

_storage() bool uses alloc io:
 data byte[4]=[255,0,1,128]
 args=[sqlite.Param.blob(data[..]),sqlite.Param.blob(data[..0]),sqlite.Param.real(-3.125)]
 writes=[
  sqlite.Command{sql="CREATE TABLE qq_data(raw BLOB, empty BLOB, score REAL, label TEXT)"},
  sqlite.Command{sql="INSERT INTO qq_data VALUES (?1, ?2, ?3, 'before')" args=args}
 ]
 sqlite.transaction(_PATH,writes) !_: return false
 rows=sqlite.query(_PATH,sqlite.Command{sql="SELECT raw,empty,score,NULL,label FROM qq_data UNION ALL SELECT zeroblob(1024),X'',1.5,NULL,''"}) !_: return false
 defer: rows.close()
 raw=rows.blob(0,0) else return false
 empty=rows.blob(0,1) else return false
 zeros=rows.blob(1,0) else return false
 label=rows.text(0,4) else return false
 if empty.len!=0||zeros.len!=1024||zeros[1023]!=0: return false
 if !_update_storage()||label!="before"||raw as str!="\xff\x00\x01\x80": return false
 if rows.real(0,2)!=-3.125||rows.real(1,2)!=1.5||rows.integer(0,2)!=none: return false
 if rows.blob(0,3)!=none||rows.real(0,3)!=none||rows.kind(0,3)!=sqlite.Kind.null: return false
 rows.text(0,0)==none&&rows.kind(0,1)==sqlite.Kind.blob&&rows.real(0,0)==none

_empty_results() bool uses alloc io:
 args=[sqlite.Param.text(""),sqlite.Param.blob("" as const []byte),sqlite.Param.null]
 sql="SELECT ?1, ?2, ?3 UNION ALL SELECT '', X'', NULL"
 rows=sqlite.query(_PATH,sqlite.Command{=sql =args}) !_: return false
 defer: rows.close()
 if rows.len()!=2||rows.width()!=3: return false
 for row..rows.len():
  if rows.kind(row,0)!=sqlite.Kind.text||rows.text(row,0)!="": return false
  raw=rows.blob(row,1) else return false
  if rows.kind(row,1)!=sqlite.Kind.blob||raw.len!=0: return false
  if rows.kind(row,2)!=sqlite.Kind.null||rows.text(row,2)!=none||rows.blob(row,2)!=none: return false
  if rows.integer(row,2)!=none||rows.real(row,2)!=none: return false
 true

_lock_write(path str,ms uint) str uses alloc io:
 writes=[sqlite.Command{sql="INSERT INTO attempts VALUES (1)"}]
 if ms==0:
  sqlite.transaction(path,writes) !step_failed: return "step_failed" !_: return "other"
 else:
  sqlite.transaction_with_timeout(path,writes,ms) catch {
   bad_args: return "bad_args"
   step_failed: return "step_failed"
   commit_failed: return "commit_failed"
   _: return "other"
  }
 "ok"

_lock_read(path str,ms uint) str uses alloc io:
 rows=sqlite.query_with_timeout(path,sqlite.Command{sql="SELECT count(*) FROM attempts"},ms) catch {
  bad_args: return "bad_args"
  prepare_failed: return "prepare_failed"
  _: return "other"
 }
 defer: rows.close()
 if rows.integer(0,0)==1: "ok" else: "wrong_rows"

_lock_attempt() i32 uses alloc io:
 setting=os.argv(2)
 path=if setting=="overflow": "not-created.sqlite" else: "qq-lock.sqlite"
 ms=match setting:
  "zero": 0
  "max": 2_147_483_647
  "overflow": 2_147_483_648
  _: 150
 start=os.now_ns()
 outcome=if os.argv(1)=="read": _lock_read(path,ms) else: _lock_write(path,ms)
 io.println(f"{outcome} {(os.now_ns()-start)/1_000_000}")
 0

main() i32 uses alloc io:
 if os.argc()>1: return _lock_attempt()
 args=[sqlite.Param.text("café\x00tea"),sqlite.Param.integer(-4294967297),sqlite.Param.null]
 rows=sqlite.query(_PATH,sqlite.Command{sql="SELECT ?1, ?2, ?3 UNION ALL SELECT '', 11, NULL" args=args}) !_: return 1
 defer: rows.close()
 if rows.len()!=2||rows.width()!=3: return 2
 if rows.text(0,0)!="café\x00tea"||rows.integer(0,1)!=-4294967297||rows.kind(0,2)!=sqlite.Kind.null: return 3
 if rows.text(1,0)!=""||rows.integer(1,1)!=11: return 4
 if rows.integer(0,0)!=none||rows.text(0,1)!=none||rows.text(0,2)!=none: return 5
 if rows.kind(0,3)!=none||rows.text(2,0)!=none||rows.integer(~0,1)!=none: return 6
 empty=sqlite.query(_PATH,sqlite.Command{sql="SELECT 1 WHERE 0"}) !_: return 7
 defer: empty.close()
 if empty.len()!=0||empty.width()!=1||empty.integer(0,0)!=none: return 8
 if _reject("SELECT 'valid' UNION ALL SELECT CAST(X'FF' AS TEXT)")!="bad_text": return 9
 // The first branch copies a row before SQLite evaluates the overflowing expression.
 late="SELECT 'copied row' UNION ALL SELECT abs(-9223372036854775808)"
 if _reject(late)!="step_failed": return 43
 fresh=sqlite.query(_PATH,sqlite.Command{sql="SELECT name FROM qq_item WHERE name='Ada'"}) !_: return 44
 defer: fresh.close()
 if fresh.len()!=1||fresh.width()!=1||fresh.text(0,0)!="Ada": return 45
 if !_storage(): return 10
 if !_empty_results(): return 46
 nan=[sqlite.Param.real(math.nan())]
 if _error(_PATH,sqlite.Command{sql="SELECT ?1" args=nan})!="bad_args": return 11
 if _reject("SELECT ?1")!="bad_args": return 12
 if _reject("SELECT 1\x00")!="bad_sql"||_reject("SELECT 1; SELECT 2")!="bad_sql": return 13
 if _reject("SELECT 7; -- trailing comment")!="success": return 14
 if _reject("SELECT 7; /* trailing comment */")!="success"||_reject("SELECT 7; /*")!="success": return 15
 if _reject("SELECT 7;\x0c")!="success"||_reject("SELECT 7; /* comment */\x0c")!="success": return 16
 if _reject("SELECT 7; -- x\rSELECT 8")!="success": return 17
 if _reject("SELECT 7; -- x\nSELECT 8")!="bad_sql": return 18
 if _reject("SELECT 7; ; -- empty statements\n; /* done */ ;")!="success": return 32
 if _reject("SELECT 7; \xef\xbb\xbf")!="success": return 33
 if _reject("SELECT 7; ; \xef\xbb\xbfSELECT 8")!="bad_sql": return 34
 if _reject("SELECT 7; \x0b")!="success": return 35
 if _reject("SELECT 7; \x0bSELECT 8")!="bad_sql": return 36
 if _reject("/* café */ SELECT 'λ'; -- done")!="success": return 39
 if _reject("/* café */ SELECT 'λ'; SELECT 8")!="bad_sql": return 40
 sql="SELECT 71"
 bounded=sqlite.query(_PATH,sqlite.Command{sql=sql[..8]}) !_: return 41
 defer: bounded.close()
 if bounded.integer(0,0)!=7: return 42
 if _reject("SELECT FROM")!="prepare_failed": return 19
 if _reject("DELETE FROM qq_item")!="wrong_mode"||!_control("COMMIT; -- trailing comment"): return 20
 if _error("bad\x00path",sqlite.Command{sql="SELECT 1"})!="bad_path": return 21
 if _error("missing/qq.sqlite",sqlite.Command{sql="SELECT 1"})!="open_failed": return 22
 invalid byte[1]=[255]
 bad=[sqlite.Param.text(invalid[..] as str)]
 if _error(_PATH,sqlite.Command{sql="SELECT ?1" args=bad})!="bad_text": return 23
 if _reject("ROLLBACK")!="wrong_mode"||_reject("ATTACH 'missing/db' AS extra")!="wrong_mode": return 24
 if !_deferred(): return 25
 if !_bad_path("")||!_bad_path(":memory:")||!_bad_path("file:tmp?mode=memory"): return 26
 if !_control("INSERT INTO qq_item VALUES ('Eve', 9) RETURNING name"): return 27
 many=sqlite.query(_PATH,sqlite.Command{sql="WITH RECURSIVE n(x) AS (VALUES(1) UNION ALL SELECT x+1 FROM n WHERE x<512) SELECT printf('%04d',x) FROM n ORDER BY x"}) !_: return 28
 defer: many.close()
 if many.len()!=512||many.text(0,0)!="0001"||many.text(511,0)!="0512": return 29
 mode=sqlite.query(_PATH,sqlite.Command{sql="SELECT journal_mode FROM pragma_journal_mode"}) !_: return 37
 defer: mode.close()
 if mode.len()!=1||mode.text(0,0)==none: return 38
 if !_control("/* blocked before prepare */ ATTACH DATABASE 'attached.sqlite' AS aux")||!_control("DETACH DATABASE main"): return 30
 if !_control("\xef\xbb\xbfATTACH DATABASE 'attached.sqlite' AS aux"): return 31
 if !_process_pragma("TeMp_StOrE_DiReCtOrY","'.'")||!_process_pragma("data_store_directory","'.'"): return 47
 // A distinct test value that exceeds the memory this isolated client needs.
 if !_process_pragma("soft_heap_limit","1099511627776"): return 48
 if !_process_pragma("hard_heap_limit","1099511627776"): return 49
 info=sqlite.query(_PATH,sqlite.Command{sql="PRAGMA table_info(qq_item)"}) !_: return 50
 defer: info.close()
 if info.len()!=2||info.text(0,1)!="name"||info.text(1,1)!="amount": return 51
 0
'''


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
        expect_rows(db, "SELECT 1 FROM sqlite_master WHERE name='qq_ref'", [])
        expect_rows(db, "SELECT name, amount FROM qq_item ORDER BY name", [("", 0), ("Ada", 42)])
        if storage:
            expect_rows(db, "SELECT * FROM qq_data", [(b"\x01\x00\xff\x7f", b"", -3.125, "after")])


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
    required = {"qq_sqlite_open", "qq_sqlite_prepare", "sqlite3_busy_timeout", "sqlite3_step"}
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
        root = Path(tmp)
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
        if not safety["ok"] or safety["extern"] != 19 or any(safety[key] != 0 for key in clean):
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
        db.rollback()

        db.execute("BEGIN EXCLUSIVE")
        attempt("read", "prepare_failed", minimum=100)
        db.rollback()

        expect_rows(db, "SELECT count(*) FROM attempts", [(0,)])
        attempt("write", "ok")
        attempt("read", "ok", setting="max")
        expect_rows(db, "SELECT n FROM attempts", [(1,)])
        attempt("write", "bad_args", setting="overflow")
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
