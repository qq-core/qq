"""Check PE32+ SQLite imports and run a retained callback with WinSQLite3 on Windows."""
import argparse
from itertools import count
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import require_output, verified_artifact
from emu_smoke import _pe_imports
from test_direct_pe_dll_search import dll

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-windows"
WIN = "-lWinSQLite3.dll"
UPSTREAM = "-lsqlite3"
COMPANION = "-lcompanion"
RUNTIME = {"kernel32.dll": ["ExitProcess"]}

REBASER = """extern struct sqlite3_rebaser
extern sqlite3_libversion_number() i32
extern sqlite3rebaser_create(out **sqlite3_rebaser) i32
extern sqlite3rebaser_delete(rebaser *sqlite3_rebaser)

main() int uses mem:
 r=0 as *sqlite3_rebaser
 if sqlite3rebaser_create(&r)!=0||r==0 as *sqlite3_rebaser: return 1
 sqlite3rebaser_delete(r)
 (sqlite3_libversion_number()<3000000) as int
"""

SESSION = r"""extern struct sqlite3
extern struct sqlite3_session
extern sqlite3_open(path const *byte,out **sqlite3) i32
extern sqlite3session_create(db *sqlite3,schema const *byte,out **sqlite3_session) i32
extern sqlite3session_delete(session *sqlite3_session)
extern sqlite3_close(db *sqlite3) i32

main() int uses mem:
 db=0 as *sqlite3
 if sqlite3_open(":memory:\0".ptr,&db)!=0: return 1
 session=0 as *sqlite3_session
 if sqlite3session_create(db,"main\0".ptr,&session)!=0: return 2
 sqlite3session_delete(session)
 sqlite3_close(db) as int
"""

STATEMENT = r"""extern struct sqlite3
extern struct sqlite3_stmt
extern struct sqlite3_snapshot
extern sqlite3_open(path const *byte,out **sqlite3) i32
extern sqlite3_prepare_v2(db *sqlite3,sql const *byte,n i32,out **sqlite3_stmt,tail uint) i32
extern sqlite3_step(stmt *sqlite3_stmt) i32
extern sqlite3_finalize(stmt *sqlite3_stmt) i32
extern sqlite3_stmt_scanstatus_reset(stmt *sqlite3_stmt)
extern sqlite3_snapshot_get(db *sqlite3,name const *byte,out **sqlite3_snapshot) i32
extern sqlite3_close(db *sqlite3) i32
extern sqlite3_stmt_scanstatus_extra() i32

main() int uses mem:
 db=0 as *sqlite3
 stmt=0 as *sqlite3_stmt
 snap=0 as *sqlite3_snapshot
 if sqlite3_open(":memory:\0".ptr,&db)!=0: return 1
 if sqlite3_prepare_v2(db,"select name from sqlite_schema\0".ptr,-1,&stmt,0)!=0: return 2
 if sqlite3_step(stmt)!=101: return 3
 sqlite3_stmt_scanstatus_reset(stmt)
 if sqlite3_finalize(stmt)!=0: return 4
 if sqlite3_snapshot_get(db,"main\0".ptr,&snap)!=1: return 5
 if sqlite3_close(db)!=0: return 6
 sqlite3_stmt_scanstatus_extra() as int
"""

COMPATIBLE = """extern sqlite3_libversion_number() i32
extern sqlite3session_companion() i32

main() int uses mem:
 (sqlite3_libversion_number()+sqlite3session_companion()) as int
"""

# Win64 passes the user data, scalar function and destructor on the stack.
QUERY = r"""extern struct sqlite3
extern struct sqlite3_stmt
extern struct sqlite3_context
extern struct sqlite3_value
extern sqlite3_open(path const *byte,out **sqlite3) i32
extern sqlite3_create_function_v2(db *sqlite3,name const *byte,n,flags i32,state *i32,
 cb fn(*sqlite3_context,i32,**sqlite3_value),step,finish uint,drop_state fn(*i32)) i32
extern sqlite3_user_data(ctx *sqlite3_context) *i32
extern sqlite3_value_int64(v *sqlite3_value) i64
extern sqlite3_result_int64(ctx *sqlite3_context,value i64)
extern sqlite3_prepare_v2(db *sqlite3,sql const *byte,n i32,out **sqlite3_stmt,tail uint) i32
extern sqlite3_bind_int64(stmt *sqlite3_stmt,param i32,value i64) i32
extern sqlite3_step(stmt *sqlite3_stmt) i32
extern sqlite3_column_int64(stmt *sqlite3_stmt,col i32) i64
extern sqlite3_close_v2(db *sqlite3) i32
extern sqlite3_finalize(stmt *sqlite3_stmt) i32

shift(ctx *sqlite3_context,n i32,args **sqlite3_value) uses mem:
 state=sqlite3_user_data(ctx)
 if n!=1||state==0 as *i32||*state!=40: return
 *state=41
 sqlite3_result_int64(ctx,sqlite3_value_int64(*args)+7)

retire(state *i32) uses mem: *state=*state+1

main() int uses mem:
 db=0 as *sqlite3
 stmt=0 as *sqlite3_stmt
 state i32=40
 if sqlite3_open(":memory:\0".ptr,&db)!=0: return 1
 if sqlite3_create_function_v2(db,"shift\0".ptr,1,1,&state,shift,0,0,retire)!=0: return 2
 if sqlite3_prepare_v2(db,"select shift(?1)\0".ptr,-1,&stmt,0)!=0: return 3
 if sqlite3_bind_int64(stmt,1,-4294967297)!=0||sqlite3_step(stmt)!=100: return 4
 if sqlite3_column_int64(stmt,0)!=-4294967290||state!=41: return 5
 // The statement keeps the function alive until finalize runs its destructor.
 if sqlite3_close_v2(db)!=0||state!=41: return 6
 if sqlite3_finalize(stmt)!=0: return 7
 state as int
"""


def check(qq, cwd):
    empty = cwd / "empty"
    empty.mkdir()
    settings = {"PATH": str(empty), "QQ_STD": str(ROOT / "std"), "QQ_HOME": str(cwd / "home"),
                "TMPDIR": str(cwd), "QQ_NO_CACHE": "1"}
    if os.name == "nt":
        settings.update(SystemRoot=os.environ["SystemRoot"], OS="Windows_NT", TEMP=str(cwd), TMP=str(cwd))
    source = cwd / "main.qq"
    cases = count(1)

    def compile_case(flags, libs, *, check):
        # Windows may keep a process image open after the child exits.
        case = next(cases)
        image = cwd / f"app-{case}.exe"
        receipt = cwd / f"receipt-{case}.json"
        build = [qq, "build", "-t", TARGET, "--strict-borrows", "--verify-output",
                 "--receipt", receipt, "-o", image, source, *flags, *libs]
        run = subprocess.run(build, cwd=cwd, env=settings, capture_output=not check, check=check, timeout=30)
        return run, image, receipt

    def reject(flags, libs, message):
        run, image, receipt = compile_case(flags, libs, check=False)
        if not run.returncode or image.exists() or receipt.exists() or message.encode() not in run.stderr:
            raise RuntimeError((flags, libs, run.returncode, run.stderr))

    def inspect_imports(flags, libs, expected, *, windows_exit=None):
        _, image, receipt = compile_case(flags, libs, check=True)
        imports = {dll: sorted(names) for dll, names in _pe_imports(image).items()}
        if imports != {**RUNTIME, **expected}:
            raise RuntimeError((flags, libs, imports, expected))
        verified_artifact(receipt.read_bytes(), image, TARGET, bool(flags))
        if windows_exit is not None and os.name == "nt":
            run = subprocess.run([image], cwd=cwd, env=settings, capture_output=True, timeout=30)
            profile = "release" if flags else "dev"
            require_output(f"WinSQLite3 {profile}", run.returncode, run.stdout, run.stderr, expected_status=windows_exit)
            print(f"WinSQLite3 {profile} query, callback and deferred destructor passed.")

    # An optional operation on a statement must come from the DLL that prepared it.
    reset = "sqlite3_stmt_scanstatus_reset"
    extra = "sqlite3_stmt_scanstatus_extra"
    statement_names = ["sqlite3_close", "sqlite3_finalize", "sqlite3_open", "sqlite3_prepare_v2",
                       "sqlite3_snapshot_get", "sqlite3_step", reset]
    imports = {"sqlite3.dll": statement_names, "companion.dll": [extra]}
    companion, early, full = (cwd / name for name in ("extensions", "early", "full"))
    for path in (companion, early, full):
        path.mkdir()
    functions = dict.fromkeys(statement_names, b"\xc3")
    dll(companion / "companion.dll", {extra: b"\xc3", reset: b"\xc3"}, 0x180000000)
    dll(full / "sqlite3.dll", functions, 0x180020000)
    dll(full / "WinSQLite3.dll", {"unrelated": b"\xc3"}, 0x180040000)
    dll(early / "libsqlite3-0.DLL", {**functions, reset: None}, 0x180060000)
    mixed, upper = cwd / "mixed", cwd / "upper"
    mixed.mkdir()
    upper.mkdir()
    partial = {n: functions[n] for n in statement_names if n != reset}
    dll(mixed / "SQLite3.dll", partial, 0x180080000)
    dll(upper / "SQLITE3.DLL", partial, 0x1800A0000)
    searched = [f"-L{companion}", COMPANION]

    for flags in ([], ["--release"]):
        source.write_text(REBASER, encoding="ascii")
        unsupported = "WinSQLite3 does not export 'sqlite3rebaser_create'"
        ambiguous = "cannot select a Windows DLL for 'sqlite3rebaser_create'"
        reject(flags, [WIN], unsupported)
        reject(flags, [COMPANION, WIN], unsupported)
        reject(flags, [WIN, UPSTREAM], ambiguous)
        reject(flags, [UPSTREAM, WIN], ambiguous)
        inspect_imports(flags, [UPSTREAM, COMPANION], {
            "sqlite3.dll": ["sqlite3_libversion_number", "sqlite3rebaser_create", "sqlite3rebaser_delete"],
        })

        # Session operations must use the same SQLite implementation as the connection.
        source.write_text(SESSION, encoding="ascii")
        reject(flags, [WIN, COMPANION], "WinSQLite3 does not export 'sqlite3session_create'")
        inspect_imports(flags, [UPSTREAM, COMPANION], {
            "sqlite3.dll": ["sqlite3_close", "sqlite3_open", "sqlite3session_create", "sqlite3session_delete"],
        })

        # Optional APIs use the connection's DLL even when a companion exports a similar name.
        source.write_text(STATEMENT, encoding="ascii")
        for libs in ([WIN], [COMPANION, WIN]):
            reject(flags, libs, "WinSQLite3 does not export 'sqlite3_stmt_scanstatus_reset'")
        for libs in ([UPSTREAM, COMPANION], [COMPANION, UPSTREAM], [*searched, UPSTREAM]):
            inspect_imports(flags, libs, imports)
        options = [*searched, f"-L{early}", "-lsqlite3.DLL", UPSTREAM]
        dll(early / "sqlite3.dll", partial, 0x180060000)
        missing = f"symbol '{reset}' is missing"
        reject(flags, [*options, f"-L{full}"], missing)
        reject(flags, [*searched, f"-L{mixed}", "-lSQLite3.DLL"], missing)
        # A cross build must find the first DLL even when no flag spells its filename exactly.
        reject(flags, [*searched, f"-L{mixed}", f"-L{full}", UPSTREAM], missing)
        reject(flags, [*searched, f"-L{upper}", UPSTREAM], missing)
        reject(flags, [*searched, f"-L{upper}", UPSTREAM, "-lSQLITE3.DLL"], missing)
        inspect_imports(flags, [*searched, f"-L{full}", f"-L{mixed}", UPSTREAM], imports)
        alternate = full / "SQLITE3.DLL"
        if not alternate.exists():
            dll(alternate, partial, 0x1800A0000)
            inspect_imports(flags, [*searched, f"-L{full}", "-lSQLite3"], imports)
            reject(flags, [*searched, f"-L{full}", "-lSQLITE3.DLL"], missing)
            alternate.unlink()
        reject(flags, [*searched, f"-L{early}", "-llibsqlite3-0.DLL"], f"data export '{reset}'")
        dll(early / "sqlite3.dll", functions, 0x10000000, machine=0x14C)
        reject(flags, options, "DLL machine does not match")
        inspect_imports(flags, [*options, f"-L{full}"], imports)

        # A similar name can belong to a companion DLL. DLL name aliases share one slot.
        source.write_text(COMPATIBLE, encoding="ascii")
        inspect_imports(flags, [WIN, "-lWINSQLITE3", COMPANION], {
            "winsqlite3.dll": ["sqlite3_libversion_number"],
            "companion.dll": ["sqlite3session_companion"],
        })

        source.write_text(QUERY, encoding="ascii")
        names = sorted(line.split("(")[0].split()[1] for line in QUERY.splitlines()
                       if line.startswith("extern sqlite3_"))
        inspect_imports(flags, [f"-L{full}", WIN], {"winsqlite3.dll": names}, windows_exit=42)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--windows-host", action="store_true", help="require live WinSQLite3 execution")
    args = parser.parse_args()
    if args.windows_host and os.name != "nt":
        parser.error("--windows-host requires Windows")
    with tempfile.TemporaryDirectory(prefix="qq-win-sqlite-", ignore_cleanup_errors=os.name == "nt") as temp:
        check(args.qq.resolve(), Path(temp).resolve())
    print("WinSQLite3 provider selection passed.")
