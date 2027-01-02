#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verify shared Win64 runtime and extern imports with no toolchain on PATH."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

from direct_host import direct_runner
from emu_smoke import _pe_imports
from verify_output import PROBE_QQ

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-windows"
# Emit separate call sites so both aliases reuse their import between heap queries.
RECHECKS = "\n".join([" if other_pid()!=process||GetProcessHeap()!=heap||pid()!=process: return 10"] * 7)
SOURCE = rf'''import std/os
extern "GetCurrentProcessId" pid() word
extern "GetCurrentProcessId" other_pid() word
extern GetModuleHandleW(name uint) uint
extern GetProcessHeap() uint
extern "GetStdHandle" handle(id word) uint
extern "WriteFile" write(h uint,p const *byte,n word,out *word,overlapped uint) i32
extern "sqrt" root(x f64) f64
extern "abs" positive(x i32) i32
extern "_getpid" crt_pid() i32
extern acoshl(x f64) f64
extern fegetround() i32
extern fesetround(mode i32) i32
extern PathCombineA(out *byte,dir,file const *byte) *byte
extern unreachable_symbol() i32

main() int uses io mem:
 process=pid()
 heap=GetProcessHeap()
 if process==0||process as uint!=os.pid(): return 1
 if GetModuleHandleW(0)==0||heap==0: return 5
{RECHECKS}
 if positive(-17)!=17||root(144.0)!=12.0||crt_pid() as word!=pid(): return 2
 x=acoshl(2.0)
 if !(x>1.31&&x<1.32)||fegetround()!=0: return 7
 if fesetround(0x0100)!=0||fegetround()!=0x0100: return 8
 if fesetround(0)!=0||fegetround()!=0: return 9
 path byte[260]
 if PathCombineA(path.ptr,"one\x00".ptr,"two\x00".ptr)!=path.ptr: return 3
 if path[3]!=92||path[4]!='t'||path[7]!=0: return 6
 written word=0
 if write(handle(0xffff_fff5),"ok".ptr,2,&written,0)==0||written!=2: return 4
 0
'''
SQLITE = r'''extern struct sqlite3
extern struct sqlite3_stmt
extern sqlite3_initialize() i32
extern sqlite3_open(path const *byte,out **sqlite3) i32
extern sqlite3_prepare_v2(db *sqlite3,sql const *byte,n i32,out **sqlite3_stmt,tail uint) i32
extern sqlite3_bind_double(stmt *sqlite3_stmt,param i32,x f64) i32
extern sqlite3_step(stmt *sqlite3_stmt) i32
extern sqlite3_column_double(stmt *sqlite3_stmt,i i32) f64
extern sqlite3_finalize(stmt *sqlite3_stmt) i32
extern sqlite3_close(db *sqlite3) i32
extern ldexp(n f64,power i32) f64
extern toupper(c i32) i32
extern isdigit(c i32) i32
extern PathIsRelativeA(s const *byte) i32
extern qsort(base *i32,n,size uint,compare fn(*i32,*i32) i32) uses mem

compare(a,b *i32) i32 uses mem:
 if *a<*b: return -1
 if *a>*b: return 1
 0

main() int uses mem:
 if toupper(97)!=65||isdigit(49)==0||PathIsRelativeA("db\0".ptr)==0: return 7
 values i32[3]=[11,-2,7]
 qsort(values.ptr,3,4,compare)
 if values[0]!=-2||values[1]!=7||values[2]!=11: return 6
 db=0 as *sqlite3
 stmt=0 as *sqlite3_stmt
 if sqlite3_initialize()!=0: return 8
 if sqlite3_open(":memory:\x00".ptr,&db)!=0: return 1
 if sqlite3_prepare_v2(db,"select ?1*7\x00".ptr,-1,&stmt,0)!=0: return 2
 if sqlite3_bind_double(stmt,1,ldexp(12.5,-1))!=0||sqlite3_step(stmt)!=100: return 3
 if sqlite3_column_double(stmt,0)!=43.75: return 4
 if sqlite3_finalize(stmt)!=0||sqlite3_close(db)!=0: return 5
 0
'''

CRT_LEGACY = r'''extern atexit(callback fn()) i32 uses state

mut called bool=false

record() uses state: called=true

main() int uses mem state: atexit(record) as int
'''
CRT_UNIVERSAL = r'''extern __acrt_iob_func(index word) *byte

main() int uses mem: (__acrt_iob_func(1) as uint==0) as int
'''
CRT_SEEK = r'''extern struct CFile
extern fopen(path,mode const *byte) *CFile
extern _fseeki64(file *CFile,offset i64,origin i32) i32
extern fgetc(file *CFile) i32
extern fclose(file *CFile) i32

main() int uses mem:
 file=fopen("crt-seek.txt\0".ptr,"rb\0".ptr)
 if file as uint==0: return 1
 if _fseeki64(file,1,0)!=0: return 2
 read=fgetc(file)
 if fclose(file)!=0: return 3
 (read!=98) as int
'''


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def verify_iat(qq, directory, settings, data):
    hosts = ("x86_64-linux", "aarch64-linux", "aarch64", "riscv64-linux")
    host = TARGET if os.name == "nt" else next((t for t in hosts if direct_runner(t, ROOT) == ()), None)
    if host is None:
        return False
    driver = directory / "probe.qq"
    driver.write_text(PROBE_QQ, encoding="utf-8")
    probe = directory / ("probe.exe" if os.name == "nt" else "probe")
    src = ROOT / "selfhost/src"
    subprocess.run([qq, "build", "--release", "-t", host, "-o", probe,
                    src / "receipt.qq", src / "verify_mc_x64.qq", driver],
                   cwd=directory, env=settings, check=True, timeout=60)

    def check_probe(image, name, diagnostic=None):
        artifact = directory / f"probe_{name}.bin"
        artifact.write_bytes(image)
        result = subprocess.run([probe, TARGET, artifact], capture_output=True, text=True, timeout=10)
        if diagnostic is None:
            require(result.returncode == 0, (name, result.returncode, result.stderr))
        else:
            require(result.returncode != 0 and diagnostic in result.stderr.lower()
                    and "error[verify-output]:" in result.stderr and "at offset 0x" in result.stderr,
                    (name, result.returncode, result.stdout, result.stderr))

    check_probe(data, "valid")

    pe, = struct.unpack_from("<I", data, 0x3C)
    count, = struct.unpack_from("<H", data, pe + 6)
    opt_size, = struct.unpack_from("<H", data, pe + 20)
    table = pe + 24 + opt_size
    headers = {data[h:h + 8].rstrip(b"\0"): h for h in range(table, table + 40 * count, 40)}
    sections = {name: struct.unpack_from("<II4xI", data, h + 8) for name, h in headers.items()}
    idata = headers[b".idata"]
    flags, = struct.unpack_from("<I", data, idata + 36)
    require(flags == 0x40000040, f"expected read-only import pages, got {flags:#x}")
    changed = bytearray(data)
    struct.pack_into("<I", changed, idata + 36, flags | 0x80000000)
    check_probe(changed, "writable_iat", "invalid pe section permissions")
    _, base, offset = sections[b".idata"]
    iat, size = struct.unpack_from("<II", data, pe + 24 + 208)
    first = offset + iat - base
    changed = bytearray(data)
    changed[first] ^= 2
    check_probe(changed, "iat_mismatch", "lookup and address tables differ")

    # The DLL terminator lies inside the IAT directory but carries no callable address.
    require(data[first + size - 8:first + size] == bytes(8), "IAT terminator is not zero")
    length, rva, text = sections[b".text"]
    pc = next(i for i in range(text, text + length - 5)
              if data[i:i + 2] == b"\xff\x15"
              and iat <= rva + i - text + 6 + struct.unpack_from("<i", data, i + 2)[0] < iat + size)
    changed = bytearray(data)
    struct.pack_into("<i", changed, pc + 2, iat + size - 8 - (rva + pc - text + 6))
    check_probe(changed, "iat_terminator", "call targets import terminator")
    return True


def check(args, directory):
    qq = args.qq.resolve()
    empty = directory / "empty"
    empty.mkdir()
    build = [qq, "build", "-t", TARGET, "--verify-output"]
    settings = dict(os.environ, PATH=str(empty), QQ_STD=str(args.std.resolve()), QQ_NO_CACHE="1")
    runner = [] if os.name == "nt" else ([args.wine.resolve()] if args.wine else None)
    source = directory / "main.qq"
    manifest = directory / "qq.toml"
    source.write_text(SOURCE, encoding="ascii")
    manifest.write_text('[package]\nname = "imports"\nversion = "1.0.0"\n\n'
                        '[link]\nlibs = ["kernel32", "UCRTBASE.dll", "shlwapi"]\n', encoding="ascii")

    def compile_case(name, flags, expected, *, exact_imports=None):
        out = directory / (name + ".exe")
        receipt = directory / (name + ".json")
        subprocess.run([*build, *flags, "--receipt", receipt, "-o", out, source], cwd=directory,
                       env=settings, check=True, timeout=30)
        meta = json.loads(receipt.read_bytes())
        if (meta["target"] != TARGET or not meta["backend_verified"]
                or meta["artifact_sha256"] != sha256(out.read_bytes()).hexdigest()
                or meta["verified_syscalls"] != 0 or meta["verified_indirect_calls"] <= 0):
            raise RuntimeError((name, meta))
        imports = _pe_imports(out)
        if exact_imports is not None and {dll: set(names) for dll, names in imports.items()} != exact_imports:
            raise RuntimeError((name, imports, exact_imports))
        if runner is not None and expected is not None:
            # Wine services may outlive this program and keep a subprocess pipe open.
            with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
                r = subprocess.run([*runner, out], cwd=directory, stdout=stdout, stderr=stderr, timeout=60)
                stdout.seek(0)
                stderr.seek(0)
                output = stdout.read()
                if r.returncode != 0 or output != expected:
                    raise RuntimeError((name, r.returncode, output, stderr.read()))
        return imports

    for name, flags in [("dev", []), ("release", ["--release", "-lc", "-lUCRT", "-lshlwapi.dll"])]:
        imports = compile_case(name, flags, b"ok")
        require(set(imports) == {"kernel32.dll", "ucrtbase.dll", "shlwapi.dll"}, imports)
        require(imports["kernel32.dll"].count("GetCurrentProcessId") == 1, imports)
        require({"GetModuleHandleW", "GetProcessHeap"} <= set(imports["kernel32.dll"]), imports)
        crt = {"sqrt", "abs", "_getpid", "acoshl", "fegetround", "fesetround"}
        require(set(imports["ucrtbase.dll"]) == crt, imports)
        require(imports["shlwapi.dll"] == ["PathCombineA"], imports)

    manifest.unlink()
    checked = verify_iat(qq, directory, settings, (directory / "release.exe").read_bytes())
    out = directory / "ambiguous.exe"
    # Two unknown DLLs are ambiguous. A named SQLite DLL owns only its own API.
    for providers in (["-lfirst", "-lsecond"], ["-lsqlite3"]):
        res = subprocess.run([*build, *providers, "-o", out, source], cwd=directory,
                             env=settings, capture_output=True, timeout=30)
        require(res.returncode and not out.exists() and b"PathCombineA" in res.stderr, res.stderr)

    source.write_text("extern unknown_provider() i32\nmain() int uses mem: unknown_provider() as int\n")
    res = subprocess.run([*build, "-lshlwapi", "-lkernel32", "-o", out, source], cwd=directory,
                         env=settings, capture_output=True, timeout=30)
    require(res.returncode and not out.exists() and b"unknown_provider" in res.stderr, res.stderr)

    # A linker alias, a data export and an x86 export cannot resolve a Win64 call.
    ucrt_names = ("getpid", "_wctype", "_o__CIacos", "_NLG_Dispatch2")
    for library, names in (("ucrt", ucrt_names), ("ws2_32", ("WSCInstallProviderAndChains",))):
        for symbol in names:
            source.write_text(f"extern {symbol}() i32\nmain() int uses mem: {symbol}() as int\n")
            res = subprocess.run([*build, "-l" + library, "-lshlwapi", "-o", out, source], cwd=directory,
                                 env=settings, capture_output=True, timeout=30)
            diagnostic = f"cannot select a Windows DLL for '{symbol}'".encode()
            require(res.returncode and not out.exists() and diagnostic in res.stderr, res.stderr)

    # No builtins use these imports. The providers must still be unambiguous.
    source.write_text(r'''extern GetModuleHandleW(name uint) uint
extern GetSystemDirectoryW(buffer uint,size word) word
extern GetComputerNameA(buffer *byte,size *word) i32
extern SetConsoleCtrlHandler(handler uint,add i32) i32
extern CreateEventW(attr uint,manual,initial i32,name uint) uint
extern SetEvent(h uint) i32
extern ResetEvent(h uint) i32
extern WaitForSingleObject(h uint,ticks word) word
extern CloseHandle(h uint) i32
extern memcpy_s(dst *byte,cap uint,src const *byte,n uint) i32
extern wcscpy(dst *half,src const *half) *half
extern wcsncat_s(dst *half,cap uint,src const *half,n uint) i32
extern inet_addr(addr const *byte) word
main() int uses mem:
 if GetModuleHandleW(0)==0||GetSystemDirectoryW(0,0)==0: return 1
 host byte[256]
 size word=256
 if GetComputerNameA(host.ptr,&size)==0||size==0: return 4
 if SetConsoleCtrlHandler(0,0)==0: return 5
 event=CreateEventW(0,1,0,0)
 if event==0||WaitForSingleObject(event,0)!=258: return 6
 if SetEvent(event)==0||WaitForSingleObject(event,0)!=0: return 7
 if ResetEvent(event)==0||WaitForSingleObject(event,0)!=258||CloseHandle(event)==0: return 8
 buf byte[10]
 if memcpy_s(buf.ptr,10,"127.0.0.1\0".ptr,10)!=0: return 2
 if inet_addr(buf.ptr)!=0x0100007f: return 3
 units=[0x61 as half,0x62 as half,0 as half]
 wide half[4]
 if wcscpy(wide.ptr,units.ptr)!=wide.ptr: return 6
 if wcsncat_s(wide.ptr,4,units.ptr,1)!=0: return 7
 if wide[0]!=0x61||wide[1]!=0x62||wide[2]!=0x61||wide[3]!=0: return 8
 0
''')
    imports = compile_case("system", ["-lKERNEL32.dll", "-lUCRT", "-lc", "-lws2_32", "-lshlwapi"], b"")
    core = {"GetModuleHandleW", "GetSystemDirectoryW", "GetComputerNameA", "SetConsoleCtrlHandler",
            "CreateEventW", "SetEvent", "ResetEvent", "WaitForSingleObject", "CloseHandle"}
    require(core <= set(imports["kernel32.dll"]) and "shlwapi.dll" not in imports, imports)
    require(set(imports["ucrtbase.dll"]) == {"memcpy_s", "wcscpy", "wcsncat_s"}, imports)
    require(imports["ws2_32.dll"] == ["inet_addr"], imports)
    # This documented kernel32 export is missing from Wine 9.0. Inspect the file without running it.
    source.write_text("extern GetConsoleHistoryInfo(info uint) i32\nextern GetDesktopWindow() uint\n"
                      "main() int uses mem: (GetDesktopWindow()!=0&&GetConsoleHistoryInfo(0)!=0) as int\n")
    subprocess.run([*build, "-lkernel32", "-luser32", "-o", out, source], cwd=directory,
                   env=settings, check=True, timeout=30)
    sdk_imports = _pe_imports(out)
    require("GetConsoleHistoryInfo" in sdk_imports["kernel32.dll"], sdk_imports)
    require(sdk_imports["user32.dll"] == ["GetDesktopWindow"], sdk_imports)
    out.unlink()
    source.write_text("extern _set_errno(value i32) i32\nextern _errno() *i32\nextern _fpreset()\n"
                      "main() int uses mem:\n _fpreset()\n if _set_errno(22)!=0: return 2\n"
                      " if *_errno()!=22: return 3\n 0\n")
    for dll in ("UCRTBASE.dll", "MSVCRT.dll"):
        imports = compile_case(dll.lower(), ["--release", "-lkernel32", "-l" + dll], b"")
        require(set(imports) == {"kernel32.dll", dll.lower()}, imports)
        require(set(imports[dll.lower()]) == {"_set_errno", "_errno", "_fpreset"}, imports)
    res = subprocess.run([*build, "-lmsvcrt", "-lucrtbase", "-o", out, source], cwd=directory,
                         env=settings, capture_output=True, timeout=30)
    require(res.returncode and not out.exists() and b"_fpreset" in res.stderr, res.stderr)
    # Both CRTs have a separate stream state. Resolve an entire single-CRT call sequence there.
    (directory / "crt-seek.txt").write_bytes(b"abc")
    cases = (("msvcrt", "-lUCRTBASE.dll", "atexit", CRT_LEGACY),
             ("ucrtbase", "-lMSVCRT.dll", "__acrt_iob_func", CRT_UNIVERSAL))
    crt_out = directory / "wrong-crt.exe"
    crt_receipt = directory / "wrong-crt.json"
    runtime = {"kernel32.dll": {"ExitProcess"}}
    for profile, flags in (("checked", []), ("release", ["--release"])):
        for crt, wrong, symbol, text in cases:
            source.write_text(text, encoding="ascii")
            res = subprocess.run([*build, *flags, wrong, "--receipt", crt_receipt, "-o", crt_out, source],
                                 cwd=directory, env=settings, capture_output=True, timeout=30)
            message = f"Windows C runtime export '{symbol}' requires -l{crt}".encode()
            if res.returncode == 0 or message not in res.stderr or crt_out.exists() or crt_receipt.exists():
                raise RuntimeError((profile, crt, res.returncode, res.stderr))
            exact = {**runtime, f"{crt}.dll": {symbol}}
            compile_case(f"crt-{crt}-{profile}", [*flags, "-l" + crt], b"", exact_imports=exact)
            # Disjoint exports are allowed if both CRTs are requested.
            pair = ["-l" + crt, wrong] if not flags else [wrong, "-l" + crt]
            compile_case(f"crt-pair-{crt}-{profile}", [*flags, *pair], b"", exact_imports=exact)
            # An explicit custom DLL can still supply an unavailable name.
            fallback = {**runtime, "custom.dll": {symbol}}
            compile_case(f"crt-custom-{crt}-{profile}", [*flags, wrong, "-lcustom"], None, exact_imports=fallback)
        source.write_text(CRT_SEEK, encoding="ascii")
        exact = {**runtime, "msvcrt.dll": {"fopen", "_fseeki64", "fgetc", "fclose"}}
        compile_case(f"crt-seek-{profile}", [*flags, "-lmsvcrt"], b"", exact_imports=exact)

    source.write_text(SQLITE, encoding="ascii")
    if not args.sqlite_dll:
        runner = None
    expected = {line.split("(")[0].split()[1] for line in SQLITE.splitlines() if line.startswith("extern sqlite3_")}
    # A distribution may ship SQLite under a versioned DLL name.
    for name, flags in [("sqlite3", ["--release", "-lsqlite3"]), ("libsqlite3-0", ["-llibsqlite3-0.dll"])]:
        dll = name + ".dll"
        if args.sqlite_dll:
            shutil.copyfile(args.sqlite_dll, directory / dll)
        imports = compile_case(name, [*flags, "-lshlwapi"], b"")
        require(set(imports[dll]) == expected, imports)
        require(set(imports["ucrtbase.dll"]) == {"qsort", "ldexp", "toupper", "isdigit"}, imports)
        require(imports["shlwapi.dll"] == ["PathIsRelativeA"], imports)

    # Similar spelling does not make a user export part of a system DLL.
    runner = None
    source.write_text('extern BCryptcustom(out uint) i32\nextern WSAcustom() i32\n'
                      'main() int uses mem: (BCryptcustom(0)+WSAcustom()) as int\n')
    imports = compile_case("explicit", ["--release", "-lshlwapi", "-lkernel32", "-lcustom"], b"")
    require(imports == {"kernel32.dll": ["ExitProcess"], "custom.dll": ["BCryptcustom", "WSAcustom"]}, imports)

    # The SDK bridge and a user's identical declaration need different providers.
    source.write_text(r'''import std/metal
extern "LoadLibraryA" _win_library_open(path const *byte) *byte uses io
extern "GetProcAddress" _win_library_symbol(handle *byte,name const *byte) *byte uses io
extern "dlopen" _sys_library_open(path const *byte,mode i32) *byte uses io
extern "dlsym" _sys_library_symbol(handle *byte,name const *byte) *byte uses io
main() int uses io state mem sync:
 if metal.available(): return 1
 h=_sys_library_open("input\0".ptr,123)
 ((_sys_library_symbol(h,"sym\0".ptr) as uint)!=789) as int
''')
    res = subprocess.run([*build, "-o", out, source], cwd=directory, env=settings, capture_output=True, timeout=30)
    require(res.returncode and not out.exists() and b"dlopen" in res.stderr, res.stderr)
    imports = compile_case("mixed", ["--release", "-lcustom"], b"")
    require({"LoadLibraryA", "GetProcAddress"} <= set(imports["kernel32.dll"]), imports)
    require(set(imports["custom.dll"]) == {"dlopen", "dlsym"}, imports)

    # The session extension belongs to SQLite itself. A loadable extension has a separate entry point.
    runner = None
    source.write_text("extern sqlite3changegroup_new(out *uint) i32\n"
                      "extern sqlite3changegroup_delete(group uint)\n"
                      "extern sqlite3_spellfix_init(db,err,api uint) i32\n"
                      "main() int uses mem:\n group uint=0\n if sqlite3changegroup_new(&group)!=0: return 1\n"
                      " sqlite3changegroup_delete(group)\n sqlite3_spellfix_init(0,0,0) as int\n")
    imports = compile_case("extension", ["-lsqlite3", "-lspellfix"], b"")
    require(set(imports["sqlite3.dll"]) == {"sqlite3changegroup_new", "sqlite3changegroup_delete"}, imports)
    require(imports["spellfix.dll"] == ["sqlite3_spellfix_init"], imports)
    source.write_text("extern sqlite3_libversion_number() i32\nextern sqlite3_sibling_version() i32\n"
                      "main() int uses mem: (sqlite3_libversion_number()+sqlite3_sibling_version()) as int\n")
    subprocess.run([*build, "-lspellfix", "-lsqlite3", "-o", out, source], cwd=directory,
                   env=settings, check=True, timeout=30)
    imports = _pe_imports(out)
    require(imports["sqlite3.dll"] == ["sqlite3_libversion_number"], imports)
    require(imports["spellfix.dll"] == ["sqlite3_sibling_version"], imports)
    out.unlink()

    # This inspection also runs on hosts whose Kernel32 does not export GetTempPath2.
    source.write_text('''extern GetTempPath2A(cap word,out *byte) word uses io mem
extern GetTempPath2W(cap word,out *half) word uses io mem
extern abs(n i32) i32

main() int uses io mem:
 narrow byte[512]
 wide half[512]
 a=GetTempPath2A(512,narrow.ptr)
 w=GetTempPath2W(512,wide.ptr)
 (a==0||a>=512||w==0||w>=512||abs(-9)!=9) as int
''', encoding="ascii")
    expected = {"kernel32.dll": {"ExitProcess", "GetTempPath2A", "GetTempPath2W"}, "ucrtbase.dll": {"abs"}}
    for flags in ([], ["--release"]):
        subprocess.run([*build, *flags, "-lkernel32", "-lucrtbase", "-o", out, source], cwd=directory,
                       env=settings, check=True, timeout=30)
        imports = {dll: set(names) for dll, names in _pe_imports(out).items()}
        if imports != expected:
            raise RuntimeError((flags, imports, expected))
    out.unlink()

    # Metadata used by C builds does not affect a direct executable with no reachable extern calls.
    manifest.write_text('[package]\nname="imports"\nversion="1.0.0"\n[link]\npkg_config=["sqlite3"]\n')
    source.write_text("extern abs(n i32) i32\nmain() int: 0\n")
    imports = compile_case("unused", [], b"")
    require(imports == {"kernel32.dll": ["ExitProcess"]}, imports)
    source.write_text("extern abs(n i32) i32\nmain() int uses mem: abs(-9) as int\n")
    res = subprocess.run([*build, "-o", out, source], cwd=directory, env=settings, capture_output=True, timeout=30)
    require(res.returncode and not out.exists() and b"direct targets support [link] libs only" in res.stderr,
            res.stderr)
    return checked


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / ("qq.exe" if os.name == "nt" else "qq"))
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--wine", type=Path, help="Also run the programs under Wine on non-Windows hosts")
    parser.add_argument("--sqlite-dll", type=Path, help="Path to the x64 sqlite3.dll for SQLite execution")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_iat_") as temp:
        checked = check(args, Path(temp).resolve())
    ran = os.name == "nt" or args.wine is not None
    tested = "built only"
    if ran:
        tested = "ran system DLL and SQLite cases" if args.sqlite_dll else "ran system DLL cases"
    verifier = "IAT verifier controls passed" if checked else "IAT verifier controls skipped on this host"
    print(f"PASS Win64 imports, IAT calls and SQLite ({tested}, extension inspected). {verifier}.")
