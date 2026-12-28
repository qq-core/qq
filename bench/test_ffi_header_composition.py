#!/usr/bin/env python3
"""Check shared records and DLL declarations in generated C and C++ headers."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
STRICT_FLAGS = ("-pedantic-errors", "-Wall", "-Wextra", "-Werror")
FIRST_API = """\
read_first(x readings.Reading) int: x.value + 11
QQ_STR_DEFINED(n int) int: n + 1
QQ_SLICE_u8_DEFINED(n int) int: n + 2
QQ_CSLICE_i64_DEFINED(n int) int: n + 3
"""
SECOND_API = """\
read_second(x readings.Reading) int: x.value * 3
text_size(text str) uint: text.len
byte_size(data []byte) uint: data.len
integer_size(data const []int) uint: data.len
"""
SHARED_CALLS = """\
#if !defined(QQ_STR_DEFINED) || !defined(QQ_SLICE_u8_DEFINED) || !defined(QQ_CSLICE_i64_DEFINED)
#error Missing shared view guards
#endif
int main(void) {
    readings_Reading reading = {7};
    uint8_t data[] = {'a', 'b'};
    qq_str text = {data, sizeof(data)};
    qq_slice_u8 bytes = {data, sizeof(data)};
    int64_t words[] = {13, 17, 19};
    qq_cslice_i64 integers = {words, 3};
    return sizeof(reading) != sizeof(int64_t)
        || read_first(reading) != 18 || read_second(reading) != 21
        || QQ_STR_DEFINED(31) != 32 || QQ_SLICE_u8_DEFINED(31) != 33
        || QQ_CSLICE_i64_DEFINED(31) != 34
        || text_size(text) != 2 || byte_size(bytes) != 2 || integer_size(integers) != 3;
}
"""
RECORD_IDENTIFIER = """\
#ifndef GUARD
#error Missing shared record guard
#endif
typedef struct { int GUARD; } Reader;
int main(void) {
    readings_Reading reading = {7};
    Reader reader = {0};
    return reader.GUARD || read_first(reading) != 18 || read_second(reading) != 21;
}
"""
CONFLICT_CONTROL = """\
int main(void) {
    readings_Reading reading = {3.25};
    return sizeof(reading) != sizeof(int64_t) || read_conflict(reading) != 3.25;
}
"""


def compilers(names: tuple[str, ...]) -> list[str]:
    found = {}
    for name in names:
        if path := shutil.which(name):
            found.setdefault(Path(path).resolve(), path)
    return list(found.values())


def run(args, cwd: Path, settings: dict[str, str], *, reject: bool = False) -> str:
    result = subprocess.run(args, cwd=cwd, env=settings, text=True, capture_output=True, timeout=45)
    ok = result.returncode == 0
    if reject:
        ok = result.returncode > 0 and "redefinition" in result.stderr and "readings_Reading" in result.stderr
    if not ok:
        expected = "a compile error" if reject else "success"
        raise SystemExit(
            f"Expected {expected} from {subprocess.list2cmdline(map(os.fspath, args))}\n"
            f"Exit {result.returncode}\n{result.stdout}{result.stderr}"
        )
    return result.stdout


def build_library(qq: Path, root: Path, settings: dict[str, str], name: str, field: str, api: str) -> Path:
    directory = root / name
    directory.mkdir()
    (directory / "readings.qq").write_text(f"struct Reading: value {field}\n", encoding="utf-8")
    (directory / "api.qq").write_text(f"import readings\n{api}\n", encoding="utf-8")
    archive = directory / f"lib{name}.a"
    run([qq, "build", "-t", "staticlib", "--emit-header", "-o", archive, "api.qq"], directory, settings)
    return archive


def consumers(root: Path, settings: dict[str, str], archives: list[Path], tool: str, standard: str) -> None:
    first, second, conflict = archives
    suffix = ".cpp" if standard == "c++11" else ".c"
    flags = [tool, f"-std={standard}", *STRICT_FLAGS]

    def check(name, libraries, body="", reject=False):
        source = root / (name + suffix)
        headers = "".join(f'#include "{lib.with_suffix(".h").relative_to(root).as_posix()}"\n' for lib in libraries)
        source.write_text(headers + body, encoding="utf-8")
        if reject:
            run([*flags, "-fsyntax-only", source], root, settings, reject=True)
        else:
            binary = root / (name + ".exe")
            run([*flags, source, *libraries, "-o", binary], root, settings)
            run([binary], root, settings)

    # The conflicting header is valid and carries its own same-sized ABI.
    check("conflict_only", (conflict,), CONFLICT_CONTROL)
    check("conflict_after", (first, conflict), reject=True)
    check("conflict_before", (conflict, first), reject=True)
    check("first_then_second", (first, second), SHARED_CALLS)
    check("second_then_first", (second, first), SHARED_CALLS)
    header = first.with_suffix(".h").read_text(encoding="utf-8")
    record_guard = re.search(r"^#ifndef (QQ_ABI_RECORD_[0-9a-f]+)$", header, re.MULTILINE)
    if record_guard is None:
        raise AssertionError(f"Missing shared record guard in {first.with_suffix('.h')}")
    check("record_guard_identifier", (first, second), RECORD_IDENTIFIER.replace("GUARD", record_guard[1]))
    print(f"PASS {tool} {standard} shared records, guard names and conflict checks")


def build_dll_header(qq: Path, root: Path, settings: dict[str, str], name: str, api: str) -> Path:
    source = root / f"{name}.qq"
    source.write_text(api, encoding="utf-8")
    output = source.with_suffix(".c")
    run([qq, "build", "-t", "dll", "--emit-header", "-o", output, source], root, settings)
    return source.with_suffix(".h")


def relocated_shared_library(qq: Path, root: Path, settings: dict[str, str], cc: str) -> None:
    built, moved = root / "built", root / "moved"
    built.mkdir()
    moved.mkdir()
    api, source = root / "relocate.qq", root / "relocate.c"
    api.write_text("answer() int: 42\n", encoding="utf-8")
    source.write_text("int main(void) { return answer() != 42; }\n", encoding="utf-8")
    for name in ("ordinary", "comma,name", r"literal\backslash", "trailing\\"):
        library = built / f"lib{name}.so"
        binary = moved / "consumer"
        run([qq, "build", "-t", "dylib", "--emit-header", "-o", library, api], root, settings)
        run([cc, "-std=c11", *STRICT_FLAGS, "-include", library.with_suffix(".h"),
             source, library, "-Wl,-rpath,$ORIGIN", "-o", binary], root, settings)
        library.rename(moved / library.name)
        run([binary], moved, settings)
    print("PASS relocated ELF libraries keep their literal basenames")


def dll_consumers(root: Path, settings: dict[str, str], headers: tuple[Path, Path],
                  clang: str, readers: list[str], standard: str) -> None:
    suffix = ".cpp" if standard == "c++11" else ".c"
    flags = [f"-std={standard}", *STRICT_FLAGS]

    def check_windows(source, symbols, extra=(), *, imported=True):
        ir = run([clang, "--target=x86_64-pc-windows-msvc", "-ffreestanding", *flags, *extra,
                  "-S", "-emit-llvm", source, "-o", "-"], root, settings)
        declarations = [line for line in ir.splitlines() if line.startswith("declare ")]
        for symbol in symbols:
            decl = next((line for line in declarations if f" @{symbol}(" in line), "")
            if not decl or ("dllimport" in decl.split()) != imported:
                raise AssertionError((source, symbol, extra, "expected dllimport", imported, declarations))

    symbols = ("QQ_API", "plain_value", "other_value")
    for pair in (headers, headers[::-1]):
        source = root / ("consumer_" + pair[0].stem + suffix)
        includes = "".join(f'#include "{header.name}"\n' for header in pair)
        source.write_text(includes + """\
#ifdef QQ_API
#error QQ_API leaked from a generated header
#endif
int64_t consume(void) { return QQ_API() + plain_value() + other_value(); }
""", encoding="utf-8")
        for tool in readers:
            run([tool, *flags, "-fsyntax-only", source], root, settings)
        check_windows(source, symbols)
        check_windows(source, symbols, ("-DQQ_STATIC",), imported=False)

    override = root / ("consumer_qq_api_override" + suffix)
    override.write_text(f'#include "{headers[1].name}"\n' + """\
#ifndef QQ_API
#error The caller's QQ_API macro was removed
#endif
int64_t consume(void) { return other_value(); }
""", encoding="utf-8")
    check_windows(override, ("other_value",), ("-DQQ_API=extern",), imported=False)
    print(f"PASS {standard} composed DLL headers, imports, and QQ_API override")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / ("qq.exe" if os.name == "nt" else "qq"))
    parser.add_argument("--require-compilers", action="store_true",
                        help="require Clang and a C++ compiler")
    args = parser.parse_args()
    cc = compilers(("clang", "gcc", "cc"))
    cxx = compilers(("clang++", "g++", "c++"))
    clang = shutil.which("clang")
    if not clang:
        if args.require_compilers:
            parser.error("Clang is required to build the libraries")
        print("SKIP generated header composition requires Clang to build the libraries")
        return
    if not cxx:
        if args.require_compilers:
            parser.error("a C++ compiler is required for the C++11 consumer")
        print("SKIP C++11 consumer because no C++ compiler is available")
    settings = dict(os.environ)
    settings.setdefault("QQ_STD", str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq-header-composition-") as temp:
        root = Path(temp).resolve()
        settings.update(LC_ALL="C", QQ_HOME=str(root / "home"), QQ_CACHE=str(root / "cache"),
                        QQ_CACHE_DIR=str(root / "checks"))
        qq = args.qq.resolve(strict=True)
        if sys.platform.startswith("linux"):
            relocated_shared_library(qq, root, settings, clang)
        archives = [
            build_library(qq, root, settings, "first", "int", FIRST_API),
            build_library(qq, root, settings, "second", "int", SECOND_API),
            build_library(qq, root, settings, "conflict", "f64", "read_conflict(x readings.Reading) f64: x.value"),
        ]
        dll_headers = (
            build_dll_header(qq, root, settings, "collision", "plain_value() int: 42\nQQ_API() int: 17\n"),
            build_dll_header(qq, root, settings, "other", "other_value() int: 9\n"),
        )
        exports = dll_headers[0].with_suffix(".def").read_text(encoding="utf-8").splitlines()
        expected = ["LIBRARY collision.dll", "EXPORTS", "    plain_value", '    "QQ_API"']
        if exports != expected:
            raise AssertionError(("DLL exports", expected, exports))
        for standard, readers in (("c11", cc), ("c++11", cxx)):
            for tool in readers:
                consumers(root, settings, archives, tool, standard)
            if readers:
                dll_consumers(root, settings, dll_headers, clang, readers, standard)


if __name__ == "__main__":
    main()
