"""Look up named exports in explicit Win64 DLL search directories."""
import argparse
import os
from pathlib import Path
import shutil
from struct import pack_into
import subprocess
import tempfile

from direct_host import direct_runner, verified_artifact
from emu_smoke import _pe_imports

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-windows"
SOURCE = """extern orchard_baskets(rows,per_row i32) i32
extern ledger_total(quantity f64,adjustment i8) f64
extern abs(v i32) i32
extern orchard_unused() i32

main() int uses mem:
 if orchard_baskets(7,4)!=31||ledger_total(12.0,-3)!=9.0||abs(-8)!=8: return 1
 0
"""
RUNTIME = {"kernel32.dll": ["ExitProcess"]}
IMPORTS = {**RUNTIME, "ucrtbase.dll": ["abs"], "orchard.dll": ["orchard_baskets"], "ledger.dll": ["ledger_total"]}
BASKETS = bytes.fromhex("89 c8 0f af c2 83 c0 03 c3")
TOTAL = bytes.fromhex("0f be c2 f2 0f 2a c8 f2 0f 58 c1 c3")


def dll(path, exports, base, machine=0x8664):
    """Write a DLL with separate code and read-only sections and no loader dependencies."""
    # Reserve four bytes after the export directory for data symbols.
    strings = [path.name, *exports, *(v for v in exports.values() if isinstance(v, str))]
    used = 40 + len(exports) * 10 + sum(len(s) + 1 for s in strings)
    ro_size = (used + 4 + 0x1FF) & ~0x1FF
    image = bytearray(0x400 + ro_size)
    image[:2] = b"MZ"
    pack_into("<I", image, 0x3C, 0x80)
    pe32 = machine == 0x14C
    opt_size, dir_offset = (0xE0, 96) if pe32 else (0xF0, 112)
    flags = 0x2103 if pe32 else 0x2023
    pack_into("<4sHHIIIHH", image, 0x80, b"PE\x00\x00", machine, 2, 0, 0, 0, opt_size, flags)
    opt, text, ro = 0x98, 0x200, 0x400
    pack_into("<HBBIII", image, opt, 0x10B if pe32 else 0x20B, 1, 0, 0x200, ro_size, 0)
    if pe32:
        pack_into("<IIIII", image, opt + 20, 0x1000, 0x2000, base, 0x1000, 0x200)
        pack_into("<HHIIIIII", image, opt + 68, 3, 0x100, 0x100000, 0x1000, 0x100000, 0x1000, 0, 16)
    else:
        pack_into("<IQII", image, opt + 20, 0x1000, base, 0x1000, 0x200)
        pack_into("<HHQQQQII", image, opt + 68, 3, 0x100, 0x100000, 0x1000, 0x100000, 0x1000, 0, 16)
    pack_into("<6H", image, opt + 40, 6, 0, 0, 0, 6, 0)
    pack_into("<II", image, opt + 56, 0x2000 + ((ro_size + 0xFFF) & ~0xFFF), 0x200)
    for index, (name, address, offset, size, flags) in enumerate([
            (b".text", 0x1000, text, 0x200, 0x60000020), (b".rdata", 0x2000, ro, ro_size, 0x40000040)]):
        pack_into("<8s6I2HI", image, opt + opt_size + index * 40,
                  name, size, address, size, offset, 0, 0, 0, 0, flags)

    count = len(exports)
    funcs, names, ords = 40, 40 + 4 * count, 40 + 8 * count
    cursor = ords + 2 * count

    def string(value):
        nonlocal cursor
        encoded = value.encode("ascii") + b"\x00"
        offset = cursor
        image[ro + offset:ro + offset + len(encoded)] = encoded
        cursor += len(encoded)
        return 0x2000 + offset

    dll_name = string(path.name)
    code = 0
    for index, (name, target) in enumerate(exports.items()):
        if isinstance(target, bytes):
            rva = 0x1000 + code
            image[text + code:text + code + len(target)] = target
            code += len(target)
        else:
            rva = string(target) if isinstance(target, str) else 0x2000 + ro_size - 4
        pack_into("<I", image, ro + funcs + 4 * index, rva)
    for index, (ordinal, name) in enumerate(sorted(enumerate(exports), key=lambda item: item[1])):
        pack_into("<I", image, ro + names + 4 * index, string(name))
        pack_into("<H", image, ro + ords + 2 * index, ordinal)
    if code > 0x200 or cursor > ro_size - 4:
        raise ValueError("DLL fixture exceeds section size")
    pack_into("<IIHH7I", image, ro, 0, 0, 0, 0, dll_name, 1, count, count,
              0x2000 + funcs, 0x2000 + names, 0x2000 + ords)
    pack_into("<II", image, opt + dir_offset, 0x2000, cursor)
    path.write_bytes(image)


def check(qq, cwd, wine, sqlite_dll=None):
    search, early, source_dir, empty = (cwd / name for name in ("dlls", "early", "src", "empty"))
    for directory in (search, early, source_dir, empty):
        directory.mkdir()
    source = source_dir / "main.qq"
    source.write_text(SOURCE, encoding="ascii")
    manifest = cwd / "qq.toml"
    runtime = (wine,) if wine else direct_runner(TARGET, ROOT)
    settings = {"PATH": str(empty), "QQ_STD": str(ROOT / "std"), "QQ_HOME": str(cwd / "home"),
                "TMPDIR": str(cwd), "QQ_NO_CACHE": "1"}
    if os.name == "nt":
        settings["SystemRoot"] = os.environ["SystemRoot"]
        settings["TEMP"] = str(cwd)
    orchard = search / "orchard.DLL"
    ledger = search / "ledger.dll"
    # Ordinals differ from sorted name indices. A prefix match can land on the decoy.
    dll(orchard, {"orchard_baskets_extra": BASKETS, "orchard_forward": "ledger.ledger_total",
                  "orchard_data": None, "orchard_baskets": BASKETS}, 0x180000000)
    dll(ledger, {"ledger_total": TOTAL}, 0x180020000)
    dll(search / "overlap.dll", {"orchard_baskets": BASKETS}, 0x180040000)
    dll(early / orchard.name, {"orchard_baskets": bytes.fromhex("c0 03 5f d6")},
        0x180060000, machine=0xAA64)
    flags = ["-lorchard.DLL", "-lledger", "-lORCHARD"]
    build = [qq, "build", "-t", TARGET]

    def compile_case(label, options, *, release=False, expected=None, error=None, execute=False,
                     work=cwd, input_file=source):
        image, receipt = work / f"{label}.exe", work / f"{label}.json"
        command = [*build, *(["--release"] if release else []), *options, input_file]
        result = subprocess.run([*command, "--verify-output", "--receipt", receipt, "-o", image],
                                cwd=input_file.parent, env=settings, capture_output=True, timeout=35)
        if error is not None:
            if result.returncode == 0 or error.encode() not in result.stderr or image.exists() or receipt.exists():
                raise ValueError((label, result.returncode, result.stderr))
            print(f"PASS {label}")
            return
        if result.returncode:
            raise ValueError((label, result.returncode, result.stderr))
        verified_artifact(receipt.read_bytes(), image, TARGET, release)
        if _pe_imports(image) != expected:
            raise ValueError((label, _pe_imports(image), expected))
        plain = work / f"{label}-plain.exe"
        subprocess.run([*command, "-o", plain], cwd=input_file.parent, env=settings, check=True, timeout=35)
        if plain.read_bytes() != image.read_bytes():
            raise ValueError(f"{label} ordinary and verified images differ")
        if execute and runtime is not None:
            with tempfile.TemporaryFile() as log:
                run = subprocess.run([*runtime, image], cwd=work, stdout=log, stderr=log, timeout=60)
                if run.returncode:
                    log.seek(0)
                    raise ValueError((label, run.returncode, log.read()))
        print(f"PASS {label}")
        return image.read_bytes()

    options = ["-L", early, f"-L{search}", *flags]
    compile_case("no-search", flags, error="cannot select a Windows DLL for 'orchard_baskets'")
    compile_case("two-providers", options, expected=IMPORTS)
    folded = compile_case("dll-case", [f"-L{search}", "-lOrchard", "-lLedger"], expected=IMPORTS)
    if b"Orchard.dll\0" not in folded or b"Ledger.dll\0" not in folded:
        raise ValueError("the build directory changed the imported DLL names")
    alternate = search / "ORCHARD.dll"
    if not alternate.exists():
        shutil.copyfile(ledger, alternate)
        # Ledger lists the directory first. A later exact spelling must still
        # win, and only a folded lookup should report both Orchard names.
        warmed = [f"-L{search}", "-lLedger"]
        compile_case("exact-case", [*warmed, "-lorchard.DLL"], expected=IMPORTS)
        compile_case("ambiguous-case", [*warmed, "-lOrchard"],
                     error="multiple DLL filenames match Orchard.dll")
        alternate.unlink()
    for provider in (orchard, ledger):
        shutil.copyfile(provider, cwd / provider.name.lower())
    if sqlite_dll:
        shutil.copyfile(sqlite_dll, cwd / "WinSQLite3.dll")
    # The system DLL can supply SQLite alongside application DLLs found in -L.
    mixed = source_dir / "mixed.qq"
    mixed.write_text("extern sqlite3_libversion_number() i32\nextern orchard_baskets(rows,per_row i32) i32\n"
                     "main() int uses mem:\n"
                     " v=sqlite3_libversion_number()\n"
                     " (v<3000000||orchard_baskets(v,2)!=v*2+3) as int\n",
                     encoding="ascii")
    mixed_image = compile_case("system-and-local",
                               [f"-L{search}", "-lWinSQLite3.dll", "-lorchard.DLL", "-lWINSQLITE3"],
                               input_file=mixed, execute=os.name == "nt" or sqlite_dll is not None,
                               expected={**RUNTIME, "winsqlite3.dll": ["sqlite3_libversion_number"],
                                         "orchard.dll": ["orchard_baskets"]})
    if b"WinSQLite3.dll\0" not in mixed_image or b"winsqlite3.dll\0" in mixed_image:
        raise ValueError("PE import table did not preserve the first requested DLL spelling")
    compile_case("wrong-machine", ["-L", early, *flags], error="DLL machine does not match x86_64-windows")
    check_headers(compile_case, early / orchard.name, options)
    dll(early / orchard.name, {"orchard_baskets": bytes.fromhex("c0 03 5f d6")},
        0x180060000, machine=0xAA64)
    compile_case("overlap", [*options, "-loverlap"], error="has more than one searched DLL provider")
    compile_case("missing-dll", [*options, "-lunavailable"], error="DLL not found in link search directories")
    package = '[package]\nname = "dll_search"\nversion = "1.0.0"\n\n[link]\nsearch = ["dlls"]\n'
    manifest.write_text(package + 'libs = ["orchard.DLL", "ledger"]\n', encoding="ascii")
    manifest_image = compile_case("manifest", [], release=True, expected=IMPORTS, execute=True)
    cli_image = compile_case("cli-release", options, release=True, expected=IMPORTS, execute=True)
    if manifest_image != cli_image:
        raise ValueError("root-relative and explicit search differ for the same providers")
    # Unused SQLite variants fill both provider lists without extra files.
    # The manifest must reuse the DLLs named on the command line.
    variants = [f"sqlite3-{i}" for i in range(192)]
    libraries = ", ".join(f'"{name}"' for name in [*variants, "ORCHARD", "LEDGER.dll"])
    manifest.write_text(package + f"libs = [{libraries}]\n", encoding="ascii")
    many = [*(f"-l{name}" for name in variants), "-lorchard.DLL", "-lledger"]
    repeated = compile_case("repeated-providers", many, release=True, expected=IMPORTS, execute=True)
    if repeated != cli_image:
        raise ValueError("repeating the same providers changed the selected DLLs")
    # These two DLL names share a lookup tag. A match still needs the full name.
    dll(search / "q4chard.dll", {"orchard_baskets": BASKETS}, 0x180080000)
    compile_case("distinct-providers", [*many, "-lq4chard"], error="has more than one searched DLL provider")
    manifest.unlink()
    # User32 comes from Windows even if the other provider has a search directory.
    mixed.write_text("extern IsCharAlphaW(ch half) i32\nextern orchard_baskets(rows,per_row i32) i32\n"
                     "main() int uses mem: (IsCharAlphaW(65)==0||orchard_baskets(7,4)!=31) as int\n",
                     encoding="ascii")
    providers = ["-lUser32.dll", "-lorchard.DLL", "-lUSER32"]
    shared = {**RUNTIME, "user32.dll": ["IsCharAlphaW"], "orchard.dll": ["orchard_baskets"]}
    explicit = compile_case("user32", providers, input_file=mixed, expected=shared, execute=True)
    searched = compile_case("user32-search", [f"-L{search}", *providers],
                            input_file=mixed, expected=shared, execute=True)
    if explicit != searched:
        raise ValueError("local DLL search changed the system provider")
    mixed.write_text("extern gSharedInfo() i32\nmain() int uses mem: gSharedInfo() as int\n", encoding="ascii")
    compile_case("user32-data", ["-luser32"], input_file=mixed, error="data export 'gSharedInfo' is not callable")
    check_dependency(qq, cwd, settings, (orchard, ledger), compile_case)
    dll(early / orchard.name, {"orchard_other": BASKETS}, 0x180060000)
    compile_case("directory-order", options, error="Windows symbol 'orchard_baskets' is missing")
    (early / orchard.name).write_bytes(b"MZ")
    compile_case("short-file", options, error="expected a valid Win64 DLL export table")

    for name, message in (("orchard_basket", "is missing from the searched DLLs"),
                          ("Orchard_baskets", "is missing from the searched DLLs"),
                          ("orchard_data", "is not callable"),
                          ("orchard_forward", "is unsupported in DLL search")):
        source.write_text(f"extern {name}() i32\nmain() int uses mem: {name}() as int\n", encoding="ascii")
        compile_case(name, [f"-L{search}", "-lorchard.DLL"], error=message)
    source.write_text("extern unused() i32\nmain() int: 0\n", encoding="ascii")
    plain = compile_case("unused-plain", [], expected=RUNTIME)
    searched = compile_case("unused-searched", [*options, "-lunavailable"], expected=RUNTIME)
    if plain != searched:
        raise ValueError("unused externs changed the executable")
    check_export_ranges(compile_case, cwd / "split")


def check_export_ranges(compile_case, work):
    work.mkdir()
    source = work / "main.qq"
    # bookshop misses booklet on a later byte, then differs from zebrafish at
    # the first byte. The second comparison cannot rule out other book names.
    dll(work / "shelf.dll", {"able": None, "bookend": BASKETS, "booklet": BASKETS,
                            "zebrafish": None}, 0x180000000)
    dll(work / "atlas.dll", {"bookshop": BASKETS}, 0x180020000)
    source.write_text("extern bookshop(a,b i32) i32\nextern bookend(a,b i32) i32\n"
                      "main() int uses mem: (bookshop(7,4)+bookend(7,4)-62) as int\n", encoding="ascii")
    compile_case("shared-prefix", ["-L.", "-lshelf", "-latlas"], work=work, input_file=source,
                 expected={**RUNTIME, "shelf.dll": ["bookend"], "atlas.dll": ["bookshop"]}, execute=True)

    # The middle pointer straddles the halves of the 8,196-byte table.
    # Looking up the short prefix first reads only part of the middle name.
    middle = "basket_" + "a" * 40
    calls = ["basket", middle, middle + "s"]
    exports = {f"z{i}": None for i in range(1023)}
    exports.update(dict.fromkeys(reversed(calls), BASKETS))
    exports.update({f"a{i:04d}": None for i in range(1023)})
    library = work / "large.dll"
    dll(library, exports, 0x180000000)
    declarations = "".join(f"extern {s}(a,b i32) i32\n" for s in calls)
    checks = "||".join(f"{s}(7,4)!=31" for s in calls)
    source.write_text(declarations + f"main() int uses mem: ({checks}) as int\n", encoding="ascii")

    def check_prefix(label):
        compile_case(label, [f"-L{work}", "-llarge"], expected={**RUNTIME, "large.dll": calls},
                     release=True, execute=True, work=work, input_file=source)

    check_prefix("large-prefix")
    # The prefix fits in the last directory window. The next lookup needs
    # the rest of the same name, still mapped in the section.
    image = bytearray(library.read_bytes())
    start = image.index(middle.encode("ascii")) - 0x400
    pack_into("<I", image, 0x98 + 116, start + len(calls[0]) + 1)
    library.write_bytes(image)
    check_prefix("large-prefix-tail")

    name = "step_" + "a" * 128
    source.write_text(f"extern {name}(a,b i32) i32\nmain() int uses mem: ({name}(7,4)!=31) as int\n", encoding="ascii")
    library = work / "split.dll"
    dll(library, {name: BASKETS}, 0x180000000)
    image = bytearray(library.read_bytes())
    start = image.index(name.encode("ascii")) - 0x400
    # End the directory inside the two-byte ordinal, then inside a long export name.
    for label, size in (("split-ordinal", 49), ("split-name", start + 125)):
        pack_into("<I", image, 0x98 + 116, size)
        library.write_bytes(image)
        compile_case(label, [f"-L{work}", "-lsplit"], expected={**RUNTIME, "split.dll": [name]},
                     release=True, execute=True, work=work, input_file=source)
    # An earlier section can map the same name without its terminator.
    # It wins even when the directory section has the complete string.
    section = 0x98 + 0xF0 + 40
    overlap = bytearray(image)
    pack_into("<H", overlap, 0x86, 3)
    overlap[section + 40:section + 80] = image[section:section + 40]
    pack_into("<4I", overlap, section + 8, len(name), 0x2000 + start, len(name), 0x400 + start)
    pack_into("<I", image, section + 8, start + len(name))
    for label, data in (("short-name", image), ("earlier-name", overlap)):
        library.write_bytes(data)
        compile_case(label, [f"-L{work}", "-lsplit"], error="expected a valid Win64 DLL export table",
                     work=work, input_file=source)


def check_headers(compile_case, candidate, options):
    dll(candidate, {"orchard_baskets": bytes.fromhex("b8 07 00 00 00 c3")}, 0x10000000, machine=0x14C)
    compile_case("valid-pe32-fallthrough", options, expected=IMPORTS)
    good = candidate.read_bytes()
    # Each invalid input precedes a valid Win64 DLL with the same name.
    fields = (
        ("foreign-exe", 0x96, 0x0103),
        ("foreign-zero-sections", 0x86, 0),
        ("foreign-short-optional-header", 0x94, 95),
        ("foreign-bad-magic", 0x98, 0x0107),
        ("win64-pe32-header", 0x84, 0x8664),
    )
    for label, offset, value in fields:
        image = bytearray(good)
        pack_into("<H", image, offset, value)
        candidate.write_bytes(image)
        compile_case(label, options, error="expected a valid Win64 DLL export table")
    for label, cutoff in (("foreign-short-section-table", 0x186), ("foreign-short-section", 0x500)):
        candidate.write_bytes(good[:cutoff])
        compile_case(label, options, error="expected a valid Win64 DLL export table")


def check_dependency(qq, cwd, settings, providers, compile_case):
    app, provider = cwd / "application", cwd / "provider"
    app.mkdir()
    directory = provider / "dlls"
    directory.mkdir(parents=True)
    (provider / "qq.toml").write_text(
        'name = "provider"\nversion = "1.0.0"\n[link]\nsearch = ["dlls"]\nlibs = ["Ledger", "Orchard"]\n',
        encoding="ascii")
    (provider / "lib.qq").write_text("value() i32: 1\n", encoding="ascii")
    for dll_path in providers:
        shutil.copyfile(dll_path, directory / dll_path.name)
        shutil.copyfile(dll_path, app / dll_path.name.lower())

    manifest = app / "qq.toml"
    deps = ('name = "application"\n[deps]\nprovider = { path = "../provider" }\n'
            '[link]\nsearch = ["optional-libs"]\n')
    grant = '[allow-unsafe]\nprovider = ["extern"]\n'
    manifest.write_text(deps + grant, encoding="ascii")
    source = app / "main.qq"
    source.write_text(SOURCE, encoding="ascii")
    subprocess.run([qq, "sync", "--json"], cwd=app, env=settings, check=True, capture_output=True, timeout=35)
    if '[[pkg]]\nname = "provider"\n' not in (app / "qq.lock").read_text(encoding="utf-8"):
        raise ValueError("expected a locked DLL provider")

    compile_case("locked-dependency", [], release=True, expected=IMPORTS, execute=True, work=app, input_file=source)
    manifest.write_text(deps, encoding="ascii")
    compile_case("dependency-grant", [], error="link_requires_extern:provider", work=app, input_file=source)
    manifest.write_text(deps + grant, encoding="ascii")
    dll_path = providers[0]
    entry = directory / dll_path.name
    entry.unlink()
    try:
        entry.with_name(entry.name.swapcase()).symlink_to(dll_path)
    except OSError as error:
        if os.name != "nt" or getattr(error, "winerror", None) != 1314:
            raise
        print("SKIP pinned DLL symlink check because Windows does not grant symlink creation")
    else:
        compile_case("dependency-symlink", [], error="expected a readable regular DLL file",
                     work=app, input_file=source)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--wine", type=Path)
    parser.add_argument("--sqlite-dll", type=Path, help="x64 SQLite DLL to load as WinSQLite3 under Wine")
    args = parser.parse_args()
    if args.sqlite_dll and not args.wine:
        parser.error("--sqlite-dll requires --wine")
    with tempfile.TemporaryDirectory(prefix="qq-dll-search-") as tmp:
        check(args.qq.resolve(), Path(tmp).resolve(), args.wine.resolve() if args.wine else None, args.sqlite_dll)
    print("Win64 named DLL search passed.")
