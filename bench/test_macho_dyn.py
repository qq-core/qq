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
extern dlopen(path const *byte,mode i32) *byte
extern dlsym(lib *byte,name const *byte) *byte
extern dlclose(lib *byte) i32
extern fopen(path,mode const *byte) *byte
extern fclose(file *byte) i32
extern abs(n i32) i32
extern sqlite3_open(path const *byte, db **sqlite3) i32
extern sqlite3_close(db *sqlite3) i32
extern sqlite3_exec(db *sqlite3,sql const *byte,cb fn(*uint,i32,**byte,**byte) i32,arg *uint,err ***byte) i32

row(out *uint,n i32,values,names **byte) i32 uses mem:
 if n!=1||**names!='n': return 1
 *out=*out*10+(**values-'0') as uint
 0

main() int uses io mem sync:
 lib=dlopen(0 as const *byte,1)
 if lib==0 as *byte: return 5
 sym=dlsym(lib,"abs\0".ptr)
 if dlclose(lib)!=0||sym==0 as *byte: return 6
 file=fopen("/dev/null\0".ptr,"r\0".ptr)
 if file==0 as *byte||fclose(file)!=0: return 7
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
import bytes: read_u32_le

main() int uses io alloc mem:
 limit=0
 for i in 1..os.argc():
  data=fs.read_all(os.argv(i)) !_ {return 2}
  r=verify_mc_a64.verify_macho(data.as_str())
  if i==1&&r.ok:
   // LC_CODE_SIGNATURE is the final load command in the original image.
   end=32+read_u32_le(data[..],20)
   limit=read_u32_le(data[..],end-8)
  if (i==1)!=r.ok||(!r.ok&&r.err_off>=limit):
   io.eprintln(f"Unexpected result for {os.argv(i)} at {r.err_off} {r.err}")
   return 1
  data.close()
 0
"""


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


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
    require(bool(flags & 0x04000000) == fallback, "nlist fallback flag")
    require(struct.unpack_from("<4I", data, stub + 64) == (
        0x80000400 if fallback else 0x80000408, 0, 0 if fallback else 12, 0), "stub section")
    require(struct.unpack_from("<4I", data, got + 64) == (0 if fallback else 6, count, 0, 0), "GOT section")
    require(ranges == (0, local, local, 0, local, count), ranges)
    require(total == local + count and entries == 2 * count, (total, entries))
    fixups, span = struct.unpack_from("<2I", data, commands[0x80000034] + 8)
    if span % 16 or start != fixups + span:
        raise AssertionError(("symbol table after chained fixups", start, fixups, span))
    require(strings + size <= signature, "string table bounds")
    if total == 0:
        if start != signature or strings != signature or size:
            raise AssertionError(("empty symbol table", start, strings, size, signature))
        corrupt.update({"empty-symbol-offset": (sym + 8, 16), "empty-string-offset": (sym + 16, 16)})
    corrupt.update({"nlist-flag": (27, 4), "stub-stride": (stub + 72, 4), "got-symbol-start": (got + 68, 1),
                    "undefined-range": (dysym + 24, 1), "indirect-count": (dysym + 60, 1),
                    "classic-relocations": (dysym + 68, 1), "signature-span": (commands[0x1D] + 15, 128)})
    if fallback:
        require(indirect == 0 and strings == start + 16 * local, "indirect symbol fallback")
        return
    require(start % 8 == 0 and indirect == start + 16 * total and strings == indirect + 8 * count, "indirect table")
    for i, (name, ordinal) in enumerate(imports.items()):
        index = local + i
        row = start + 16 * index
        offset, kind, section, desc, value = struct.unpack_from("<IBBHQ", data, row)
        require((kind, section, desc, value) == (1, 0, ordinal << 8, 0), (name, kind, section, desc, value))
        require(0 < offset < size, ("name offset", offset))
        at = strings + offset
        require(data[at:data.index(0, at, strings + size)] == name.encode(), name)
        for first in (0, count):
            require(struct.unpack_from("<I", data, indirect + 4 * (first + i)) == (index,), (first, index))
        if i == 0:
            corrupt.update({"stub-indirect-index": (indirect, 1), "got-indirect-index": (indirect + 4 * count, 1),
                            "nlist-ordinal": (row + 7, 1), "nlist-name": (strings + offset, 1)})


def inspect(data):
    """Follow each load command, stub, chained pointer and import to its provider."""
    magic, cpu, _, _, ncmds, size = struct.unpack_from("<6I", data)
    require((magic, cpu) == (0xFEEDFACF, 0x0100000C), (magic, cpu))
    libs, sections, corrupt, commands = [], {}, {}, {}
    pos = 32
    for _ in range(ncmds):
        cmd, length = struct.unpack_from("<II", data, pos)
        commands[cmd] = pos
        require(length % 8 == 0 and length >= 8 and pos + length <= 32 + size, (cmd, length))
        if cmd == 0xC:  # LC_LOAD_DYLIB
            off, = struct.unpack_from("<I", data, pos + 8)
            name = data[pos + off:pos + length]
            require(name.endswith(b"\0"), name)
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
    require(pos == 32 + size, (pos, size))
    require(struct.unpack_from("<I", data, 24)[0] & 0x80, "MH_TWOLEVEL")
    version = commands[0x32] + 8
    require(struct.unpack_from("<4I", data, version) == (1, 0xB0000, 0xB0000, 0), "macOS platform and SDK")
    corrupt.update({"platform": (version, 1), "minimum": (version + 4, 1), "sdk": (version + 8, 1)})
    uid = data[commands[0x1B] + 8:commands[0x1B] + 24]
    signature, span = struct.unpack_from("<2I", data, commands[0x1D] + 8)
    directory = signature + 20
    hashes, ident = struct.unpack_from(">2I", data, directory + 16)
    require((hashes, ident) == (124, 88) and signature + span == len(data), (hashes, ident, signature, span))
    require(data[directory + ident:directory + hashes] == b"qq-" + uid.hex().encode() + b"\0", "signing identifier")
    require(data[directory + hashes:] == b"".join(
        hashlib.sha256(data[i:min(i + 16384, signature)]).digest() for i in range(0, signature, 16384)), "page hashes")
    va, stubs, stub_off, _ = sections[b"__stubs"]
    got_va, got, got_off, _ = sections[b"__got"]
    # Preserve valid stub opcodes while changing the target address.
    corrupt.update({"stub-page": (stub_off + 3, 32), "stub-slot": (stub_off + 5, 4),
                    "got-index": (got_off, 1), "got-next": (got_off + 6, 16),
                    "page-start": (start + 78, 1), "import-count": (start + 16, 1),
                    "symbol-pool": (start + 15, 128)})
    version, _, table, pool, count, fmt, encoding = struct.unpack_from("<7I", fixups)
    require(version == encoding == 0 and fmt in (1, 3), (version, encoding, fmt))
    require(count * 8 == len(got) and count * 12 == len(stubs), ("stub count", count))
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
        require(slot == got_va + 8 * i and branch == 0xD61F0200, ("stub target", slot))
        pointer, = struct.unpack_from("<Q", got, i * 8)
        next_slot = 2 if i + 1 < count and (i + 1) % 2048 else 0
        require(pointer == (1 << 63) | (next_slot << 51) | i, ("chained pointer", i))
        if fmt == 1:
            word, = struct.unpack_from("<I", fixups, table + i * 4)
            ordinal, offset = word & 255, word >> 9
        else:
            word, addend = struct.unpack_from("<QQ", fixups, table + i * 16)
            require(addend == 0, addend)
            ordinal, offset = word & 65535, word >> 32
        name = fixups[pool + offset:fixups.index(0, pool + offset)].decode()
        entry = row + i * (4 if fmt == 1 else 16)
        require(1 <= ordinal <= len(libs), (name, ordinal))
        # Keep both ordinal fields consistent to test provider checks directly.
        if name == "_abs" and len(libs) > 2:
            want = 254 if fmt == 1 else 65534
        elif name in ("_sqlite3_open", "_sqlite3changegroup_new", "_sqlite3_spellfix_init",
                      "_sqlite3_sibling_version") or (name == "_compressBound" and ZLIB in libs):
            want = 1
        elif name == "_sqlite3_version" and SQLITE in libs:
            want = libs.index(SQLITE) + 1
        else:
            want = ordinal
        if want != ordinal:
            mask = ordinal ^ want
            edits = (entry, mask & 255)
            if fmt == 3:
                edits += (entry + 1, mask >> 8)
            if len(libs) <= 253:
                first, = struct.unpack_from("<I", data, commands[2] + 8)
                local, = struct.unpack_from("<I", data, commands[11] + 12)
                edits += (first + (local + i) * 16 + 7, mask & 255)
            corrupt[name + "-provider"] = edits
        require(name not in imports, name)
        imports[name] = ordinal
    require(list(imports) == sorted(imports), "import order")
    inspect_indirect(data, commands, sections, libs, imports, corrupt)
    return libs, imports, corrupt


def controls(probe, cwd, data, corrupt):
    """Each changed field must fail before the verifier compares signature page hashes."""
    files = [cwd / "valid"]
    files[0].write_bytes(data)
    for field, edits in corrupt.items():
        changed = bytearray(data)
        for offset, mask in zip(edits[::2], edits[1::2]):
            changed[offset] ^= mask
        files.append(cwd / field)
        files[-1].write_bytes(changed)
    subprocess.run([probe, *files], cwd=cwd, check=True, timeout=30)


def check(qq, cwd):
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

    def build(*flags, verified=True, explicit=True, output=exe):
        target_flags = ["-t", "aarch64"] if explicit else []
        verify_flags = ["--verify-output", "--receipt", receipt] if verified else []
        args = [qq, "build", *target_flags, *verify_flags, *flags, "-o", output, source]
        subprocess.run(args, cwd=cwd, env=tools, check=True, timeout=60)
        data = output.read_bytes()
        if verified:
            report = json.loads(receipt.read_text())
            require(report["backend_verified"] and report["artifact_sha256"] == hashlib.sha256(data).hexdigest(), "receipt")
        return data

    def reject(message, *flags):
        exe.unlink(missing_ok=True)
        res = subprocess.run([qq, "build", "-t", "aarch64", *flags, "-o", exe, source],
                             cwd=cwd, env=tools, capture_output=True, timeout=30)
        require(res.returncode and not exe.exists() and message in res.stderr, res.stderr)
        return res.stderr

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
        require(libs == [SYSTEM, SQLITE], libs)
        require(imports["_abs"] == imports["_cos"] == imports["_write"] == 1, imports)
        for name in ("open", "close", "changes", "exec"):
            require(imports["_sqlite3_" + name] == 2, name)
        require(imports["_sqlite3changegroup_new"] == imports["_sqlite3changegroup_delete"] == 2, imports)
        controls(probe, cwd, data, corrupt)
        if native:
            require(subprocess.check_output([exe], timeout=30) == b"sqlite-ok\n", "SQLite output")
        if build(*profile, "-llibSystem.B.dylib", "-lSystem.B.dylib",
                 "-llibsqlite3.0.dylib", "-lsqlite3.dylib", "-llibsqlite3.dylib") != data:
            raise AssertionError("system dylib aliases changed the image")
        manifest.write_text('name="db-client"\nversion="1.0.0"\n[link]\nlibs=["sqlite3"]\n')
        require(build(*profile, verified=False) == build(*profile) == data, "verification changed image")
        if native:
            require(build(*profile, explicit=False) == data, "implicit target mismatch")
            out = subprocess.check_output([qq, "run", *profile, source], cwd=cwd, env=tools, timeout=30)
            require(out == b"sqlite-ok\n", out)
        manifest.unlink()
    if native:
        source.write_text('extern sqlite3_libversion_number() i32\n'
                          'test "system SQLite": assert(sqlite3_libversion_number()>3000000)\n')
        for flags in ([], ["-t", "aarch64", "--verify-output"]):
            out = subprocess.check_output([qq, "test", *flags, "-lsqlite3", "--json", source],
                                          cwd=cwd, env=tools, timeout=30)
            require(json.loads(out)["passed"] == 1, out)

    extensions = ('extern sqlite3_spellfix_init(db,err,api uint) i32\n'
                  'extern sqlite3_sibling_version() i32\n')
    calls = "sqlite3_spellfix_init(0,0,0)+sqlite3_sibling_version()"
    source.write_text(extensions + CLIENT.replace("abs(-59)", f"abs({calls})"))
    data = build("-lspellfix", "-lsqlite3", "-lspellfix")
    require(build("-llibspellfix.dylib", "-lsqlite3", output=cwd / "renamed") == data, "alias changed image")
    libs, imports, corrupt = inspect(data)
    controls(probe, cwd, data, corrupt)
    require(libs == [SYSTEM, "@executable_path/libspellfix.dylib", SQLITE], libs)
    require(imports["_sqlite3_spellfix_init"] == imports["_sqlite3_sibling_version"] == 2, imports)
    require(imports["_sqlite3_open"] == 3 and imports["_write"] == 1, imports)
    require(imports["_abs"] == imports["_cos"] == 1, imports)
    error = reject(b"Use -L", "-lspellfix", "-lsqlite3", "-laux")
    require(b"sqlite3_sibling_version" in error, error)
    source.write_text(CLIENT)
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
        reject(b"valid dylib stem", bad)
    # A macro spelling, a longer name and a different case belong to the sibling.
    zapi = "extern compressBound(n uint) uint\nextern zlibCompileFlags() uint\n"
    zcalls = "(compressBound(1)+zlibCompileFlags()) as i32"
    extra = "extern deflateInit() i32\nextern compressBounded() i32\nextern ZlibVersion() i32\n"
    calls += f"+{zcalls}+deflateInit()+compressBounded()+ZlibVersion()"
    source.write_text(extensions + zapi + extra + CLIENT.replace("abs(-59)", f"abs({calls})"))
    _, imports, _ = inspect(build("-lz", "-lsqlite3", "-lprobe"))
    for name in ("_sqlite3_spellfix_init", "_sqlite3_sibling_version", "_deflateInit", "_compressBounded", "_ZlibVersion"):
        require(imports[name] == 4, name)
    source.write_text(zapi + CLIENT.replace("abs(-59)", f"abs({zcalls})"))
    # Chained imports widen at ordinal 241. Nlists can describe ordinals through 253.
    for ordinal, mode in ((240, []), (241, []), (253, []), (254, []), (254, ["--profile"])):
        data = build(*mode, *(f"-ll{i}" for i in range(ordinal - 3)), "-lsqlite3", "-lz")
        libs, imports, corrupt = inspect(data)
        controls(probe, cwd, data, corrupt)
        if len(libs) != ordinal or libs[-2:] != [SQLITE, ZLIB]:
            raise AssertionError((ordinal, libs))
        expected = {"_compressBound": ordinal, "_zlibCompileFlags": ordinal,
                    "_sqlite3_exec": ordinal - 1, "_write": 1}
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
        require(imports["_sqlite3_version"] == libs.index(sibling) + 1, imports)
        require(imports["_sqlite3_libversion_number"] == libs.index(SQLITE) + 1, imports)
        controls(probe, cwd, data, corrupt)
    for flags in ([], ["-lz"], ["-lspellfix", "-laux"]):
        reject(b"a SQLite data export needs one sibling dylib", "-lsqlite3", *flags)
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
    require(list(imports.values()).count(2) == 2052, "second fixup page")
    controls(probe, cwd, data, corrupt)
    # C driver metadata is unused when there are no emitted extern calls.
    manifest.write_text('name="db-client"\nversion="1.0.0"\n[link]\npkg_config=["sqlite3"]\n')
    source.write_text("extern abs(n i32) i32\nmain() int: 0\n")
    build()
    source.write_text("extern abs(n i32) i32\nmain() int uses mem: abs(-9) as int\n")
    reject(b"direct targets support [link] libs only")
    # Runtime imports survive unused C-driver metadata and retain libSystem with siblings.
    source.write_text("main() int uses io sync:\n if signal_install()==0: return 1\n 0\n")
    data = build()
    libs, imports, _ = inspect(data)
    require(libs == [SYSTEM] and imports["_sigaction"] == 1, libs)
    manifest.unlink()
    source.write_text(SIGNAL_CLIENT)
    for profile in ([], ["--release"], ["--release", "--profile"]):
        data = build(*profile, "-lsqlite3")
        libs, imports, _ = inspect(data)
        require(libs == [SYSTEM, SQLITE] and imports["_sigaction"] == imports["_signal"] == 1, imports)
        require(imports["_sqlite3_open"] == 2, imports)
        if native:
            subprocess.run([exe], check=True, timeout=30)
    data = build("-lprobe", "-lsqlite3")
    _, imports, _ = inspect(data)
    for name in ("abs", "raise", "sigaction", "signal", "dlopen", "dlsym", "dlclose", "fopen", "fclose"):
        require(imports["_" + name] == 1, name)
    require(imports["_sqlite3_open"] == 3, imports)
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
        require(images[0] == images[1], "unused extern changed raw indirect-call code")
    from test_macho_search import check_search
    check_search(qq, cwd / "search", tools, inspect, lambda data, edits: controls(probe, cwd, data, edits))
    print("Mach-O imports passed." + (" SQLite and zlib executed on arm64 macOS." if native else " Cross inspection only."))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    with tempfile.TemporaryDirectory(prefix="qq-macho-dyn-") as td:
        check(parser.parse_args().qq.resolve(), Path(td).resolve())
