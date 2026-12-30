#!/usr/bin/env python3
"""Check ARM64 import providers and execute SQLite and zlib on Apple Silicon."""
import argparse
import hashlib
import json
import platform
import struct
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SYSTEM = "/usr/lib/libSystem.B.dylib"
SQLITE = "/usr/lib/libsqlite3.dylib"
ZLIB = "/usr/lib/libz.1.dylib"
ZCLIENT = r"""extern zlibVersion() const *byte
extern compressBound(n uint) uint
extern adler32(seed uint,data const *byte,n u32) uint
extern crc32(seed uint,data const *byte,n u32) uint

main() int uses mem:
 if *zlibVersion()==0||compressBound(64)<=64: return 1
 input="123456789"
 if adler32(1,input.ptr,9)!=0x091e01de: return 2
 if crc32(0,input.ptr,9)!=0xcbf43926: return 3
 0
"""

CLIENT = r"""extern struct sqlite3
extern struct sqlite3_changegroup
extern sqlite3changegroup_new(out **sqlite3_changegroup) i32
extern sqlite3changegroup_delete(group *sqlite3_changegroup)
extern sqlite3_open(path const *byte,db **sqlite3) i32 uses io mem
extern sqlite3_close(db *sqlite3) i32 uses io mem
extern sqlite3_exec(db *sqlite3,sql const *byte,cb,arg,err uint) i32 uses io mem
extern sqlite3_changes(db *sqlite3) i32 uses io mem
extern abs(n i32) i32
extern cos(x f64) f64

main() int uses io mem:
 group=0 as *sqlite3_changegroup
 if sqlite3changegroup_new(&group)!=0: return 4
 sqlite3changegroup_delete(group)
 db=0 as *sqlite3
 if sqlite3_open(":memory:\0".ptr,&db)!=0: return 1
 sql="create table t(i integer); insert into t values (1),(2);\0"
 rc=sqlite3_exec(db,sql.ptr,0,0,0)
 n=sqlite3_changes(db)
 if sqlite3_close(db)!=0||rc!=0||n!=2: return 2
 if cos(0.0)!=1.0||abs(-59)!=59: return 3
 io.println("sqlite-ok")
 0
"""


SIGNAL_CLIENT = r"""extern struct sqlite3
extern raise(sig i32) i32
extern abs(n i32) i32
extern sqlite3_open(path const *byte, db **sqlite3) i32
extern sqlite3_close(db *sqlite3) i32
extern sqlite3_exec(db *sqlite3,sql const *byte,cb fn(*uint,i32,**byte,**byte) i32,arg *uint,err ***byte) i32

row(out *uint,n i32,values,names **byte) i32 uses mem:
 if n!=1||**names!='n': return 1
 *out=*out*10+(**values-'0') as uint
 0

main() int uses io mem sync:
 sys_reset_child_signal()
 if signal_install()==0||raise(15)!=0: return 1
 if signal_take()!=15||abs(-7)!=7: return 2
 db=0 as *sqlite3
 if sqlite3_open(":memory:\0".ptr,&db)!=0: return 3
 val uint=0
 sql="select 4 as n union all select 2;\0"
 rc=sqlite3_exec(db,sql.ptr,row,&val,0 as ***byte)
 if sqlite3_close(db)!=0||rc!=0||val!=42: return 4
 0
"""


PROBE = """import verify_mc_a64

main() int uses io alloc mem:
 for i in 1..os.argc():
  data=fs.read_all(os.argv(i)) !_ {return 2}
  r=verify_mc_a64.verify_macho(data.as_str())
  if (i==1)!=r.ok:
   io.eprintln(f"Unexpected result for {os.argv(i)} at {r.err_off} {r.err}")
   return 1
  data.close()
 0
"""


def inspect_indirect(data, commands, sections, libs, imports, corrupt):
    """Check that each stub and GOT entry names its exact chained import."""
    stub, got = (sections[name][3] for name in (b"__stubs", b"__got"))
    sym, dysym = commands[2], commands[11]
    start, total, strings, size = struct.unpack_from("<4I", data, sym + 8)
    ranges = struct.unpack_from("<6I", data, dysym + 8)
    indirect, entries = struct.unpack_from("<2I", data, dysym + 56)
    signature, = struct.unpack_from("<I", data, commands[0x1D] + 8)
    flags, = struct.unpack_from("<I", data, 24)
    local = ranges[1]
    fallback = len(libs) > 253
    count = 0 if fallback else len(imports)
    assert bool(flags & 0x04000000) == fallback
    assert struct.unpack_from("<4I", data, stub + 64) == (
        0x80000400 if fallback else 0x80000408, 0, 0 if fallback else 12, 0)
    assert struct.unpack_from("<4I", data, got + 64) == (0 if fallback else 6, count, 0, 0)
    assert ranges == (0, local, local, 0, local, count)
    assert total == local + count and entries == 2 * count
    fixups, span = struct.unpack_from("<2I", data, commands[0x80000034] + 8)
    if span % 16 or start != fixups + span:
        raise AssertionError(("symbol table after chained fixups", start, fixups, span))
    assert strings + size <= signature
    if total == 0:
        if start != signature or strings != signature or size:
            raise AssertionError(("empty symbol table", start, strings, size, signature))
        corrupt.update({"empty-symbol-offset": (sym + 8, 16), "empty-string-offset": (sym + 16, 16)})
    corrupt.update({"nlist-flag": (27, 4), "stub-stride": (stub + 72, 4), "got-symbol-start": (got + 68, 1),
                    "undefined-range": (dysym + 24, 1), "indirect-count": (dysym + 60, 1),
                    "classic-relocations": (dysym + 68, 1), "signature-span": (commands[0x1D] + 15, 128)})
    if fallback:
        assert indirect == 0 and strings == start + 16 * local
        return
    assert start % 8 == 0 and indirect == start + 16 * total and strings == indirect + 8 * count
    for i, (name, ordinal) in enumerate(imports.items()):
        index = local + i
        row = start + 16 * index
        offset, kind, section, desc, value = struct.unpack_from("<IBBHQ", data, row)
        nlist_ordinal = 0xFE if ordinal == 0xFFFE else ordinal
        assert (kind, section, desc, value) == (1, 0, nlist_ordinal << 8, 0)
        assert 0 < offset < size
        at = strings + offset
        assert data[at:data.index(0, at, strings + size)] == name.encode()
        for first in (0, count):
            assert struct.unpack_from("<I", data, indirect + 4 * (first + i)) == (index,)
        if i == 0:
            corrupt.update({"stub-indirect-index": (indirect, 1), "got-indirect-index": (indirect + 4 * count, 1),
                            "nlist-ordinal": (row + 7, 1), "nlist-name": (strings + offset, 1)})


def inspect(data):
    """Follow each load command, stub, chained pointer and import to its provider."""
    magic, cpu, _, _, ncmds, size = struct.unpack_from("<6I", data)
    assert (magic, cpu) == (0xFEEDFACF, 0x0100000C)
    libs, sections, corrupt, commands = [], {}, {}, {}
    pos = 32
    for _ in range(ncmds):
        cmd, length = struct.unpack_from("<II", data, pos)
        commands[cmd] = pos
        assert length % 8 == 0 and length >= 8 and pos + length <= 32 + size
        if cmd == 0xC:  # LC_LOAD_DYLIB
            off, = struct.unpack_from("<I", data, pos + 8)
            name = data[pos + off:pos + length]
            assert name.endswith(b"\0")
            libs.append(name.rstrip(b"\0").decode())
            corrupt["library-path"] = pos + off, 1
        elif cmd == 0x80000034:  # LC_DYLD_CHAINED_FIXUPS
            start, count = struct.unpack_from("<II", data, pos + 8)
            fixups = data[start:start + count]
            corrupt["fixup-size"] = pos + 15, 128
        elif cmd == 0x19:  # LC_SEGMENT_64
            nsects, = struct.unpack_from("<I", data, pos + 64)
            for i in range(nsects):
                header = pos + 72 + 80 * i
                section, _, addr, size_bytes, off = struct.unpack_from("<16s16sQQI", data, header)
                sections[section.rstrip(b"\0")] = addr, data[off:off + size_bytes], off, header
        pos += length
    assert pos == 32 + size
    va, stubs, stub_off, _ = sections[b"__stubs"]
    got_va, got, got_off, _ = sections[b"__got"]
    # Preserve valid stub opcodes while changing the target address.
    corrupt.update({"stub-page": (stub_off + 3, 32), "stub-slot": (stub_off + 5, 4),
                    "got-index": (got_off, 1), "got-next": (got_off + 6, 16),
                    "page-start": (start + 78, 1), "import-count": (start + 16, 1),
                    "symbol-pool": (start + 15, 128)})
    version, _, table, pool, count, fmt, encoding = struct.unpack_from("<7I", fixups)
    assert version == encoding == 0 and fmt in (1, 3)
    assert count * 8 == len(got) and count * 12 == len(stubs)
    if count > 2048:
        # A bind must end at the last slot of each 16 KiB page, then restart at offset zero.
        corrupt.update({"cross-page-next": (got_off + 2047 * 8 + 6, 16), "second-page-start": (start + 80, 1)})
    row = start + table
    if fmt == 1:
        corrupt.update({"weak": (row + 1, 1), "name-offset": (row + 1, 2)})
    else:
        corrupt.update({"weak": (row + 2, 1), "name-offset": (row + 4, 1), "addend": (row + 8, 1)})
    imports = {}
    for i in range(count):
        adrp, ldr, branch = struct.unpack_from("<III", stubs, 12 * i)
        pages = ((adrp >> 5 & 0x7FFFF) << 2) | (adrp >> 29 & 3)
        slot = ((va + i * 12) & ~0xFFF) + (pages << 12) + ((ldr >> 10 & 0xFFF) << 3)
        assert slot == got_va + 8 * i and branch == 0xD61F0200
        pointer, = struct.unpack_from("<Q", got, i * 8)
        next_slot = 2 if i + 1 < count and (i + 1) % 2048 else 0
        assert pointer == (1 << 63) | (next_slot << 51) | i
        if fmt == 1:
            word, = struct.unpack_from("<I", fixups, table + i * 4)
            ordinal, offset = word & 255, word >> 9
        else:
            word, addend = struct.unpack_from("<QQ", fixups, table + i * 16)
            assert addend == 0
            ordinal, offset = word & 65535, word >> 32
        name = fixups[pool + offset:fixups.index(0, pool + offset)].decode()
        entry = row + i * (4 if fmt == 1 else 16)
        if name in ("_sqlite3_open", "_sqlite3changegroup_new"):
            corrupt[name + "-to-system"] = (entry, ordinal ^ 1)
        if name == "_compressBound" and ZLIB in libs:
            corrupt["zlib-to-system"] = (entry, ordinal ^ 1)
        if name == "_sqlite3_version" and SQLITE in libs:
            corrupt[name + "-to-sqlite"] = (entry, ordinal ^ (libs.index(SQLITE) + 1))
        if name in ("_sqlite3_spellfix_init", "_sqlite3_sibling_version"):
            corrupt[name + "-invalid-ordinal"] = (entry, 1)
            if fmt == 1:
                corrupt[name + "-to-system"] = (entry, ordinal ^ 1)
        assert name not in imports
        imports[name] = ordinal
    assert list(imports) == sorted(imports)
    inspect_indirect(data, commands, sections, libs, imports, corrupt)
    return libs, imports, corrupt


def controls(probe, cwd, data, corrupt):
    """Require a clean verification result and a rejection for every changed field."""
    files = [cwd / "valid"]
    files[0].write_bytes(data)
    for field, (offset, mask) in corrupt.items():
        changed = bytearray(data)
        changed[offset] ^= mask
        files.append(cwd / field)
        files[-1].write_bytes(changed)
    subprocess.run([probe, *files], cwd=cwd, check=True, timeout=30)


def check(qq, cwd):
    if not __debug__:
        raise SystemExit("Mach-O import checks require Python assertions")
    source = cwd / "main.qq"
    exe, receipt = cwd / "app", cwd / "receipt.json"

    host = platform.system(), platform.machine().lower()
    target = {("Linux", "x86_64"): "x86_64-linux", ("Linux", "aarch64"): "aarch64-linux",
              ("Darwin", "arm64"): "aarch64", ("Windows", "amd64"): "x86_64-windows"}[host]
    # Give the direct backend no C compiler or linker to invoke.
    tools = {"PATH": str(cwd / "empty"), "QQ_STD": str(ROOT / "std"), "QQ_HOME": str(cwd / "home")}
    probe = cwd / ("probe.exe" if host[0] == "Windows" else "probe")
    driver = cwd / "probe.qq"
    driver.write_text(PROBE)
    subprocess.run([qq, "build", "--release", "-t", target, "-o", probe,
                    ROOT / "selfhost/src/verify_mc_a64.qq", driver], cwd=cwd, env=tools, check=True, timeout=60)

    def build(*flags, verified=True, explicit=True):
        target_flags = ["-t", "aarch64"] if explicit else []
        verify_flags = ["--verify-output", "--receipt", receipt] if verified else []
        args = [qq, "build", *target_flags, *verify_flags, *flags, "-o", exe, source]
        subprocess.run(args, cwd=cwd, env=tools, check=True, timeout=60)
        data = exe.read_bytes()
        if verified:
            report = json.loads(receipt.read_text())
            assert report["backend_verified"] and report["artifact_sha256"] == hashlib.sha256(data).hexdigest()
        return data

    native = host == ("Darwin", "arm64")
    manifest = cwd / "qq.toml"
    source.write_text(ZCLIENT)
    for profile in ([], ["--release"]):
        data = build(*profile, "-lz")
        libs, imports, corrupt = inspect(data)
        names = ("_zlibVersion", "_compressBound", "_adler32", "_crc32")
        if libs != [SYSTEM, ZLIB] or any(imports[name] != 2 for name in names):
            raise AssertionError((libs, imports))
        controls(probe, cwd, data, corrupt)
        if build(*profile, "-llibz.dylib", "-lz.1", "-llibz.1.dylib") != data:
            raise AssertionError("zlib aliases changed the image")
        manifest.write_text('name="z-client"\nversion="1.0.0"\n[link]\nlibs=["libz.1.dylib"]\n')
        if build(*profile, verified=False) != data or build(*profile, "-lz") != data:
            raise AssertionError("package and CLI zlib imports disagree")
        if native:
            if build(*profile, explicit=False) != data:
                raise AssertionError("automatic target changed zlib imports")
            subprocess.run([exe], check=True, timeout=30)
            subprocess.run([qq, "run", *profile, source], cwd=cwd, env=tools, check=True, timeout=30)
        manifest.unlink()
    source.write_text(CLIENT)
    for profile in ([], ["--release"]):
        data = build(*profile, "-lm", "-lc", "-lSystem.B", "-lsqlite3.0", "-lsqlite3")
        libs, imports, corrupt = inspect(data)
        assert libs == [SYSTEM, SQLITE]
        assert imports["_abs"] == imports["_cos"] == imports["_write"] == 1
        for name in ("open", "close", "changes", "exec"):
            assert imports["_sqlite3_" + name] == 2
        assert imports["_sqlite3changegroup_new"] == imports["_sqlite3changegroup_delete"] == 2
        controls(probe, cwd, data, corrupt)
        if native:
            assert subprocess.check_output([exe], timeout=30) == b"sqlite-ok\n"
        if build(*profile, "-llibSystem.B.dylib", "-lSystem.B.dylib",
                 "-llibsqlite3.0.dylib", "-lsqlite3.dylib", "-llibsqlite3.dylib") != data:
            raise AssertionError("system dylib aliases changed the image")
        manifest.write_text('name="db-client"\nversion="1.0.0"\n[link]\nlibs=["sqlite3"]\n')
        assert build(*profile, verified=False) == build(*profile) == data
        if native:
            assert build(*profile, explicit=False) == data
            out = subprocess.check_output([qq, "run", *profile, source], cwd=cwd, env=tools, timeout=30)
            assert out == b"sqlite-ok\n"
        manifest.unlink()
    if native:
        source.write_text('extern sqlite3_libversion_number() i32\n'
                          'test "system SQLite": assert(sqlite3_libversion_number()>3000000)\n')
        for flags in ([], ["-t", "aarch64", "--verify-output"]):
            out = subprocess.check_output([qq, "test", *flags, "-lsqlite3", "--json", source],
                                          cwd=cwd, env=tools, timeout=30)
            assert json.loads(out)["passed"] == 1

    extensions = ('extern sqlite3_spellfix_init(db,err,api uint) i32\n'
                  'extern sqlite3_sibling_version() i32\n')
    calls = "sqlite3_spellfix_init(0,0,0)+sqlite3_sibling_version()"
    source.write_text(extensions + CLIENT.replace("abs(-59)", f"abs({calls})"))
    data = build("-lspellfix", "-lsqlite3", "-laux", "-lspellfix")
    libs, imports, corrupt = inspect(data)
    controls(probe, cwd, data, corrupt)
    assert libs == [SYSTEM, "@executable_path/libspellfix.dylib", SQLITE, "@executable_path/libaux.dylib"]
    assert imports["_sqlite3_spellfix_init"] == imports["_sqlite3_sibling_version"] == 0xFE
    assert imports["_sqlite3_open"] == 3 and imports["_write"] == 1
    # CLI and package spellings share a load command and preserve provider order.
    manifest.write_text('name="db-client"\nversion="1.0.0"\n[link]\n'
                        'libs=["libssl.3.dylib","Provider.dylib","Provider","libProvider.dylib.dylib",'
                        '"libx.dylib","libsqlite3.dylib"]\n')
    data = build("-lssl.3")
    manifest.unlink()
    if build("-llibssl.3.dylib", "-lProvider.dylib", "-llibProvider.dylib", "-llibProvider.dylib.dylib",
             "-lx", "-lsqlite3", "-lssl.3") != data:
        raise AssertionError("CLI and package dylib aliases produced different images")
    libs, imports, corrupt = inspect(data)
    if libs != [SYSTEM, "@executable_path/libssl.3.dylib", "@executable_path/Provider.dylib",
                "@executable_path/libProvider.dylib", "@executable_path/libProvider.dylib.dylib",
                "@executable_path/libx.dylib", SQLITE]:
        raise AssertionError(libs)
    if imports["_sqlite3_open"] != 7 or imports["_write"] != 1:
        raise AssertionError(imports)
    corrupt["provider-slash"] = data.index(b"Provider.dylib") + 1, ord("r") ^ ord("/")
    corrupt["reserved-sibling"] = data.index(b"libx.dylib") + 3, ord("x") ^ ord("c")
    controls(probe, cwd, data, corrupt)
    for bad in ("-l.dylib", "-llib.dylib"):
        if exe.exists():
            exe.unlink()
        res = subprocess.run([qq, "build", "-t", "aarch64", bad, "-o", exe, source],
                             cwd=cwd, env=tools, capture_output=True, timeout=30)
        if not res.returncode or exe.exists() or b"valid dylib stem" not in res.stderr:
            raise AssertionError((bad, res))
    # A macro spelling, a longer name and a different case belong to the sibling.
    extra = ("extern compressBound(n uint) uint\nextern zlibCompileFlags() uint\n"
             "extern deflateInit() i32\nextern compressBounded() i32\nextern ZlibVersion() i32\n")
    calls += "+(compressBound(1)+zlibCompileFlags()) as i32+deflateInit()+compressBounded()+ZlibVersion()"
    source.write_text(extensions + extra + CLIENT.replace("abs(-59)", f"abs({calls})"))
    # Chained imports widen at ordinal 241. Nlists can describe ordinals through 253.
    for ordinal, mode in ((240, []), (241, []), (253, []), (254, []), (254, ["--profile"])):
        data = build(*mode, *(f"-ll{i}" for i in range(ordinal - 3)), "-lsqlite3", "-lz")
        libs, imports, corrupt = inspect(data)
        controls(probe, cwd, data, corrupt)
        if len(libs) != ordinal or libs[-2:] != [SQLITE, ZLIB]:
            raise AssertionError((ordinal, libs))
        expected = {"_compressBound": ordinal, "_zlibCompileFlags": ordinal,
                    "_sqlite3_exec": ordinal - 1, "_write": 1}
        for name in ("_sqlite3_spellfix_init", "_sqlite3_sibling_version", "_deflateInit",
                     "_compressBounded", "_ZlibVersion"):
            expected[name] = 0xFE if ordinal <= 240 else 0xFFFE
        for name, want in expected.items():
            if imports[name] != want:
                raise AssertionError((name, imports[name], want))
    # A SQLite data export must use the sibling function regardless of load order.
    source.write_text('extern sqlite3_libversion_number() i32\nextern "sqlite3_version" companion_version() i32\n'
                      'main() int uses mem: (sqlite3_libversion_number()+companion_version()) as int\n')
    sibling = "@executable_path/libspellfix.dylib"
    for flags in (["-lsqlite3", "-lspellfix"], ["-lspellfix", "-lz", "-lsqlite3", "-llibspellfix.dylib"]):
        data = build(*flags)
        libs, imports, corrupt = inspect(data)
        assert imports["_sqlite3_version"] == libs.index(sibling) + 1, imports
        assert imports["_sqlite3_libversion_number"] == libs.index(SQLITE) + 1, imports
        controls(probe, cwd, data, corrupt)
    exe.unlink()
    for flags in ([], ["-lz"], ["-lspellfix", "-laux"]):
        res = subprocess.run([qq, "build", "-t", "aarch64", "-lsqlite3", *flags, "-o", exe, source], cwd=cwd,
                             env=tools, capture_output=True, timeout=30)
        assert res.returncode and not exe.exists() and b"a SQLite data export needs one sibling dylib" in res.stderr
    # Exercise both sides of the first page boundary without any system SDK.
    parts = [f"part{i}" for i in range(9)]
    for part in parts:
        names = [f"{part}_item{j}" for j in range(228)]
        (cwd / (part + ".qq")).write_text("".join(f"extern {n}() i32\n" for n in names)
                                        + "read() i32 uses mem:\n x i32=0\n"
                                        + "".join(f" x+={n}()\n" for n in names) + " x\n")
    source.write_text("".join(f"import {part}\n" for part in parts) + "main() int uses mem:\n x i32=0\n"
                      + "".join(f" x+={part}.read()\n" for part in parts) + " x as int\n")
    data = build("--release", "-lprobe")
    _, imports, corrupt = inspect(data)
    assert list(imports.values()).count(0xFE) == 2052
    controls(probe, cwd, data, corrupt)
    # C driver metadata is unused when there are no emitted extern calls.
    manifest.write_text('name="db-client"\nversion="1.0.0"\n[link]\npkg_config=["sqlite3"]\n')
    source.write_text("extern abs(n i32) i32\nmain() int: 0\n")
    build()
    source.write_text("extern abs(n i32) i32\nmain() int uses mem: abs(-9) as int\n")
    exe.unlink()
    res = subprocess.run([qq, "build", "-t", "aarch64", "-o", exe, source], cwd=cwd,
                         env=tools, capture_output=True, timeout=30)
    assert res.returncode and not exe.exists() and b"direct targets support [link] libs only" in res.stderr, res.stderr
    # Runtime imports survive unused C-driver metadata and retain libSystem with siblings.
    source.write_text("main() int uses io sync:\n if signal_install()==0: return 1\n 0\n")
    data = build()
    libs, imports, _ = inspect(data)
    assert libs == [SYSTEM] and imports["_sigaction"] == 1
    manifest.unlink()
    source.write_text(SIGNAL_CLIENT)
    for profile in ([], ["--release"], ["--release", "--profile"]):
        data = build(*profile, "-lsqlite3")
        libs, imports, _ = inspect(data)
        assert libs == [SYSTEM, SQLITE] and imports["_sigaction"] == imports["_signal"] == 1
        assert imports["_sqlite3_open"] == 2
        if native:
            subprocess.run([exe], check=True, timeout=30)
    data = build("-lprobe", "-lsqlite3")
    _, imports, _ = inspect(data)
    assert imports["_abs"] == 0xFE and imports["_sigaction"] == imports["_signal"] == 1
    assert imports["_sqlite3_open"] == 3
    # An unused extern must leave raw QQ function-pointer calls unchanged.
    raw = """minus(x i32) i32: x-2

apply(f fn(i32) i32,x i32) i32 uses mem: f(x)

main() int uses mem: (apply(minus,1) as int)+1
"""
    for mode in ([], ["--release"]):
        images = []
        for prefix in ("", "extern abs(x i32) i32\n"):
            source.write_text(prefix + raw)
            subprocess.run([qq, "build", "-t", "aarch64-raw", *mode, "-o", exe, source],
                           cwd=cwd, env=tools, check=True, timeout=30)
            images.append(exe.read_bytes())
        assert images[0] == images[1], "unused extern changed raw indirect-call code"
    from test_macho_search import check_search
    check_search(qq, cwd / "search", tools, inspect, lambda data, edits: controls(probe, cwd, data, edits))
    print("Mach-O imports passed." + (" SQLite and zlib executed on arm64 macOS." if native else " Cross inspection only."))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    with tempfile.TemporaryDirectory(prefix="qq-macho-dyn-") as td:
        check(parser.parse_args().qq.resolve(), Path(td).resolve())
