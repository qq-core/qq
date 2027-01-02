"""Verify PE32+ imports and keep known DLL data exports out of function calls."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner, matches_target, unique_fields
from emu_smoke import _pe_imports
from verify_receipts import build_probe, check_receipt_schema, replay_counts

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


def checked_build(build, cwd):
    image, receipt = cwd / "checked.exe", cwd / "receipt.json"
    return [*build, "--verify-output", "--receipt", receipt, "-o", image], image, receipt


def check_binding(build, cwd, tools, probe, release, expected_imports):
    cwd.mkdir()
    command, image, receipt = checked_build(build, cwd)
    subprocess.run(command, check=True, timeout=30, cwd=cwd, env=tools)
    proof = json.loads(receipt.read_bytes(), object_pairs_hook=unique_fields)
    check_receipt_schema(proof, image, TARGET, True)
    if proof["release"] is not release:
        raise ValueError(f"{cwd.name}: wrong receipt profile")
    replay_counts(probe, TARGET, image, proof)
    if proof["verified_syscalls"] != 0 or proof["verified_indirect_calls"] == 0:
        raise ValueError(f"{cwd.name}: expected verified import calls and zero syscalls")
    ordinary = cwd / "ordinary.exe"
    subprocess.run([*build, "-o", ordinary], check=True, timeout=30, cwd=cwd, env=tools)
    data = image.read_bytes()
    if not matches_target(data, TARGET) or data != ordinary.read_bytes():
        raise ValueError(f"{cwd.name}: ordinary and verified PE images must match")
    imports = {dll: sorted(names) for dll, names in _pe_imports(image).items()}
    if imports != expected_imports:
        raise ValueError(f"{cwd.name}: expected PE imports {expected_imports!r}, got {imports!r}")
    print(f"PASS {cwd.name} PE bindings, identical artifacts and verifier counters")


def check_rejection(build, cwd, tools, messages):
    command, image, receipt = checked_build(build, cwd)
    result = subprocess.run(command, capture_output=True, timeout=30, cwd=cwd, env=tools)
    if result.returncode == 0 or image.exists() or receipt.exists():
        raise ValueError(f"expected link rejection without an artifact or receipt: {result!r}")
    if not any(message.encode() in result.stderr for message in messages):
        raise ValueError(f"expected one of {messages!r}, got {result.stderr!r}")


def check_imports(qq, cwd, tools, probe, release):
    profile = "release" if release else "dev"
    work = cwd / profile
    work.mkdir()
    source = work / "main.qq"
    build = [qq, "build", "-t", TARGET, source, *(["--release"] if release else [])]
    source.write_text(SOURCE, encoding="ascii")
    for sqlite, flags in (("sqlite3", ["-lsqlite3", "-lcompanion"]),
                          ("libsqlite3-0", ["-lcompanion", "-llibsqlite3-0.dll"])):
        check_binding([*build, *flags], work / f"{profile}-{sqlite}", tools, probe, release,
                      {"kernel32.dll": ["ExitProcess"], f"{sqlite}.dll": ["sqlite3_libversion_number"],
                       "companion.dll": list(DATA)})
    no_provider = tuple(f"cannot select a Windows DLL for '{name}'" for name in DATA)
    for other in ([], ["-lshlwapi"], ["-lfirst", "-lsecond"]):
        check_rejection([*build, "-lsqlite3", *other], work, tools, no_provider)

    for lib, symbol in (("ucrt", "_wctype"), ("UCRTBASE.DLL", "_mbcasemap"),
                        ("msvcrt", "__argc"), ("MSVCRT.DLL", "_iob")):
        source.write_text(f"extern {symbol}() i32\nmain() int uses mem: {symbol}() as int\n", encoding="ascii")
        check_rejection([*build, "-l" + lib], work, tools, (f"Windows data export '{symbol}' is not callable",))

    # The companion supplies _wctype as a function. The last callable name
    # in the UCRT catalog still belongs to the CRT.
    source.write_text("extern _wctype() i32\n"
                      "extern wmemmove_s(dst *half,capacity uint,src const *half,n uint) i32\n"
                      "main() int uses mem:\n"
                      " src half=81\n dst half=0\n"
                      " if wmemmove_s(&dst,1,&src,1)!=0: return 1\n"
                      " _wctype() as int\n", encoding="ascii")
    check_binding([*build, "-lucrt", "-lcompanion"], work / f"{profile}-companion", tools, probe, release,
                  {"kernel32.dll": ["ExitProcess"], "companion.dll": ["_wctype"], "ucrtbase.dll": ["wmemmove_s"]})
    print(f"PASS {profile} seven rejected DLL bindings left no outputs")


def check(qq, cwd):
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_HOME=str(cwd / "home"), QQ_NO_CACHE="1")
    (cwd / "empty").mkdir()
    tools = dict(settings, PATH=str(cwd / "empty"))
    probe_dir = cwd / "verifier"
    probe_dir.mkdir()
    probe = build_probe(qq, ROOT, probe_dir, settings, direct=direct_runner("x86_64-linux", ROOT) == ())
    for release in (False, True):
        check_imports(qq, cwd, tools, probe, release)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", required=True, type=Path)
    with tempfile.TemporaryDirectory(prefix="qq-pe-sqlite-") as tmp:
        check(parser.parse_args().qq.resolve(), Path(tmp).resolve())
    print("PE function and data provider selection passed.")
