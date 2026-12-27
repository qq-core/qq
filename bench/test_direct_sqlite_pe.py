"""Check that SQLite's data exports cannot satisfy PE function imports."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile

from emu_smoke import _pe_imports

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-windows"
DATA = ("sqlite3_data_directory", "sqlite3_temp_directory", "sqlite3_version")
SOURCE = '''extern sqlite3_libversion_number() i32
extern "sqlite3_data_directory" own_data() i32
extern "sqlite3_temp_directory" own_temp() i32
extern "sqlite3_version" own_version() i32

main() int uses mem:
 if sqlite3_libversion_number()<3000000: return 1
 if own_data()!=13||own_temp()!=20||own_version()!=27: return 2
 0
'''


def check(qq, cwd):
    source, image, receipt = (cwd / n for n in ("main.qq", "app.exe", "receipt.json"))
    source.write_text(SOURCE, encoding="ascii")
    tools = {"PATH": str(cwd / "empty"), "QQ_STD": str(ROOT / "std"), "QQ_HOME": str(cwd / "home")}
    build = [qq, "build", "-t", TARGET, "--verify-output", "--receipt", receipt, "-o", image, source]
    for sqlite, flags in (("sqlite3", ["-lsqlite3", "-lcompanion"]),
                          ("libsqlite3-0", ["-lcompanion", "-llibsqlite3-0.dll"])):
        subprocess.run([*build, *flags], check=True, timeout=30, cwd=cwd, env=tools)
        imports = {dll: sorted(names) for dll, names in _pe_imports(image).items()}
        assert imports == {"kernel32.dll": ["ExitProcess"], f"{sqlite}.dll": ["sqlite3_libversion_number"],
                           "companion.dll": list(DATA)}, imports
        meta = json.loads(receipt.read_text())
        assert meta["backend_verified"] and meta["artifact_sha256"] == sha256(image.read_bytes()).hexdigest(), meta
        image.unlink()
        receipt.unlink()

    for other in ([], ["-lshlwapi"], ["-lfirst", "-lsecond"]):
        res = subprocess.run([*build, "-lsqlite3", *other], capture_output=True, timeout=30, cwd=cwd, env=tools)
        assert res.returncode and not image.exists() and not receipt.exists(), res
        assert any(f"cannot select a Windows DLL for '{name}'".encode() in res.stderr for name in DATA), res.stderr


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", required=True, type=Path)
    with tempfile.TemporaryDirectory(prefix="qq-pe-sqlite-") as tmp:
        check(parser.parse_args().qq.resolve(), Path(tmp).resolve())
    print("PE SQLite provider selection passed.")
