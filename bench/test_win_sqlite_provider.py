"""Check WinSQLite3 and upstream SQLite provider selection in verified PE32+ images."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile

from emu_smoke import _pe_imports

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

COMPATIBLE = """extern sqlite3_libversion_number() i32
extern sqlite3session_companion() i32

main() int uses mem:
 (sqlite3_libversion_number()+sqlite3session_companion()) as int
"""


def check(qq, cwd):
    empty = cwd / "empty"
    empty.mkdir()
    settings = {"PATH": str(empty), "QQ_STD": str(ROOT / "std"), "QQ_HOME": str(cwd / "home"),
                "TMPDIR": str(cwd), "QQ_NO_CACHE": "1"}
    source = cwd / "main.qq"
    image = cwd / "app.exe"
    receipt = cwd / "receipt.json"
    build = [qq, "build", "-t", TARGET, "--verify-output", "--receipt", receipt, "-o", image, source]

    def reject(flags, libs, message):
        run = subprocess.run([*build, *flags, *libs], cwd=cwd, env=settings, capture_output=True, timeout=30)
        if not run.returncode or image.exists() or receipt.exists() or message.encode() not in run.stderr:
            raise RuntimeError((flags, libs, run.returncode, run.stderr))

    def inspect_imports(flags, libs, expected):
        subprocess.run([*build, *flags, *libs], cwd=cwd, env=settings, check=True, timeout=30)
        imports = {dll: sorted(names) for dll, names in _pe_imports(image).items()}
        if imports != {**RUNTIME, **expected}:
            raise RuntimeError((flags, libs, imports, expected))
        meta = json.loads(receipt.read_bytes())
        if (not meta["backend_verified"] or meta["target"] != TARGET or meta["release"] != bool(flags)
                or meta["artifact_sha256"] != sha256(image.read_bytes()).hexdigest()):
            raise RuntimeError((flags, libs, meta))
        image.unlink()
        receipt.unlink()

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

        # A similar name can belong to a companion DLL. DLL name aliases share one slot.
        source.write_text(COMPATIBLE, encoding="ascii")
        inspect_imports(flags, [WIN, "-lWINSQLITE3", COMPANION], {
            "winsqlite3.dll": ["sqlite3_libversion_number"],
            "companion.dll": ["sqlite3session_companion"],
        })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-win-sqlite-") as temp:
        check(args.qq.resolve(), Path(temp).resolve())
    print("WinSQLite3 provider selection passed.")
