#!/usr/bin/env python3
"""Keep public DLL exports distinct from the Win32 functions used by the library."""
import argparse
import os
from pathlib import Path
import re
import shutil
import tempfile

from test_ffi_header_composition import ROOT, STRICT_FLAGS, run

SOURCE = """\
import std/os
ticks() uint uses io: os.now_ns()
QueryPerformanceCounter(n uint) uint: n+1
Sleep() uint: 932
GetACP() uint: 437
message(i uint) byte: "GetACP("[i]
"""
HOST = """\
#include "api.h"
int main(void) {
    return !ticks() || QueryPerformanceCounter(100) != 101 || Sleep() != 932 || GetACP() != 437;
}
"""


def check_coff(root, invoke, build):
    # Force both the Clang and Microsoft C paths against SDK declarations without a Windows sysroot.
    include = root / "include"
    include.mkdir()
    for name in ("string.h", "stdio.h", "stdlib.h"):
        (include / name).touch()
    (include / "sdk.h").write_text(
        "__declspec(dllimport) unsigned int __stdcall GetACP(void);\n"
        "__declspec(dllimport) void __stdcall Sleep(unsigned long);\n", encoding="ascii")
    (root / "sdk.qq").write_text("GetACP() uint: 437\nSleep() uint: 932\n", encoding="ascii")
    (root / "client.c").write_text(
        '#include "sdk.h"\nint main(void) { return GetACP() != 437 || Sleep() != 932; }\n', encoding="ascii")
    invoke(*build, "-t", "dll", "--emit-def", "-o", "sdk.c", "sdk.qq")
    linker = shutil.which("lld-link")
    dump = shutil.which("x86_64-w64-mingw32-objdump")
    for arch in ("i686", "x86_64"):
        cc = ["clang", f"--target={arch}-pc-windows-msvc", "-std=c11", "-ffreestanding", "-Werror", "-c"]
        for opts in ([], ["-U__clang__"]):
            invoke(*cc, *opts, "-Iinclude", "-include", "include/sdk.h", "-DQQ_STATIC", "sdk.c", "-o", "lib.obj")
            invoke(*cc, *opts, "-DQQ_STATIC", "client.c", "-o", "client.obj")
            if linker:
                invoke(linker, "/nodefaultlib", "/entry:main", "/subsystem:console", "client.obj", "lib.obj")
        if not linker:
            continue
        invoke(*cc, "-include", "include/sdk.h", "sdk.c", "-o", "lib.obj")
        invoke(*cc, "client.c", "-o", "client.obj")
        # The DLL export and its cdecl import library need different spellings on i686.
        for extra in ([], ["/def:sdk.def"]):
            invoke(linker, "/dll", "/noentry", "/nodefaultlib", "/out:sdk.dll", *extra, "lib.obj")
            invoke(linker, "/nodefaultlib", "/entry:main", "/subsystem:console", "client.obj", "sdk.lib")
            if dump:
                for image in ("sdk.dll", "client.exe"):
                    words = invoke(dump, "-p", image).split()
                    if any(name not in words for name in ("GetACP", "Sleep")):
                        raise SystemExit(f"Wrong {arch} COFF names in {image}")


def check_archive(root, invoke, build):
    # A legacy cdecl call must extract only its own adapter. The SDK still supplies the other import.
    (root / "both.qq").write_text(
        "GetACP() uint: 1000001\nGetOEMCP() uint: 1000002\nGetLastError() u32: 1000003\n", encoding="ascii")
    invoke(*build, "-t", "staticlib", "-o", "both.a", "both.qq")
    (root / "system.c").write_text(
        "#include <windows.h>\nunsigned sdk(void) { unsigned cp = GetACP(); SetLastError(12345); return cp; }\n",
        encoding="ascii")
    clients = {
        "paired": ('#include "both.h"', "GetACP() != 1000001 || GetOEMCP() != 1000002 || GetLastError() != 1000003"),
        # An SDK call without dllimport must still reach the Windows thunk.
        "legacy": ("extern unsigned long long GetOEMCP(void); extern unsigned long __stdcall GetLastError(void);",
                   "GetLastError() != 12345 || GetOEMCP() != 1000002"),
    }
    for name, (decl, check) in clients.items():
        (root / "mixed.c").write_text(
            f"{decl}\nunsigned sdk(void);\nint main(void) {{ unsigned cp = sdk();\n"
            f"    return !cp || cp == 1000001 || {check}; }}\n", encoding="ascii")
        invoke("clang", "-std=c11", "mixed.c", "system.c", "both.a", "-o", name + ".exe")
        invoke(root / (name + ".exe"))


def check(root, qq, settings):
    def invoke(*args):
        return run(args, root, settings)

    # A release trap can embed the input filename. Neither it nor a literal should trigger a static alias.
    source = "export-GetACP(.qq"
    (root / source).write_text(SOURCE, encoding="utf-8")
    (root / "host.c").write_text(HOST, encoding="utf-8")
    build = [qq, "build", "--release", "--emit-header"]
    check_coff(root, invoke, build)
    if os.name == "nt":
        check_archive(root, invoke, build)
    invoke(*build, "-t", "dll", "--emit-def", "-o", "api.c", source)
    invoke(*build, "-t", "staticlib", "-o", "archive.a", source)
    # The static archive header needs no QQ_STATIC flag in the consuming translation unit.
    (root / "archive.c").write_text(HOST.replace("api.h", "archive.h"), encoding="utf-8")
    for std, lang in (("c11", "c"), ("c++11", "c++")):
        flags = ["clang", "--target=x86_64-pc-windows-msvc", "-ffreestanding", "-x", lang, f"-std={std}",
                 *STRICT_FLAGS, "-S", "-emit-llvm", "-o", "-"]
        dll = invoke(*flags, "host.c")
        static = invoke(*flags, "-DQQ_STATIC", "host.c")
        archive = invoke(*flags, "archive.c")
        for name in ("QueryPerformanceCounter", "Sleep", "GetACP"):
            if not re.search(rf"^declare .*dllimport .*@{name}\(", dll, re.MULTILINE):
                raise SystemExit(f"Missing DLL import for {name} in {std}")
            if any(f"@{name}(" in ir for ir in (static, archive)):
                raise SystemExit(f"Static {name} would bind to a Windows import in {std}")

    cc32 = shutil.which("i686-w64-mingw32-gcc")
    if cc32:
        # stdcall decoration already distinguishes Windows imports from existing cdecl clients.
        (root / "old.c").write_text("extern unsigned long long Sleep(void);\n"
                                    "int main(void) { return Sleep() != 932; }\n", encoding="utf-8")
        invoke(cc32, "-std=c11", "-O2", "-DQQ_STATIC", "-c", "api.c", "-o", "static32.o")
        for host in ("old.c", "host.c"):
            invoke(cc32, "-std=c11", "-DQQ_STATIC", "-Wl,--disable-stdcall-fixup", host, "static32.o", "-o", "host.exe")
    cc = shutil.which("x86_64-w64-mingw32-gcc")
    if not cc:
        print("PASS Windows C and C++ declarations, skipped MinGW links")
        return
    dlltool = shutil.which("x86_64-w64-mingw32-dlltool")
    objdump = shutil.which("x86_64-w64-mingw32-objdump")
    calls = ["GetACP", "QueryPerformanceCounter", "Sleep", "ticks"]
    expected = sorted([*calls, "message"])

    def consumer(library):
        invoke(cc, "-std=c11", "host.c", library, "-o", "host.exe")
        if objdump:
            # A successful link can still bind the call to Kernel32.
            imports = invoke(objdump, "-p", "host.exe").split("DLL Name: api.dll")
            entries = imports[-1].split("\n\n")[0].split()
            if len(imports) != 2 or any(name not in entries for name in calls):
                raise SystemExit(f"Wrong import provider for {library}")

    invoke(cc, "-std=c11", "-O2", "-c", "api.c", "-o", "api.o")
    for extra in ([], ["api.def"]):
        invoke(cc, "-shared", "api.o", *extra, "-Wl,--out-implib,api.a,--output-def,names.def", "-o", "api.dll")
        exports = (root / "names.def").read_text(encoding="utf-8").split("EXPORTS\n")[-1]
        if sorted(row.split()[0] for row in exports.splitlines() if row.strip()) != expected:
            raise SystemExit(f"Wrong DLL exports\n{exports}")
        consumer("api.a")
    if dlltool:
        invoke(dlltool, "--def", "api.def", "--output-lib", "from-def.a")
        consumer("from-def.a")
    invoke(cc, "-std=c11", "-O2", "-DQQ_STATIC", "-c", "api.c", "-o", "static.o")
    invoke(cc, "-std=c11", "-DQQ_STATIC", "host.c", "static.o", "-o", "host.exe")
    invoke(cc, "-std=c11", "archive.c", "static.o", "-o", "archive.exe")
    # An existing caller can keep its own prototype for the unrelated public name.
    (root / "plain.c").write_text("extern unsigned long long GetACP(void);\n"
                                  "int main(void) { return GetACP() != 437; }\n", encoding="utf-8")
    invoke(cc, "-std=c11", "plain.c", "static.o", "-o", "plain.exe")
    # A legal explicit link name can equal the first choice for a private wrapper.
    (root / "ext.qq").write_text('extern "qqr_export_GetACP" _inner(x uint) uint\n'
                                 'GetACP(x uint) uint uses mem:\n trust: return _inner(x)+1\n', encoding="utf-8")
    (root / "provider.c").write_text("unsigned long long qqr_export_GetACP(unsigned long long x){return x+1;}\n",
                                     encoding="utf-8")
    invoke(*build, "-t", "dll", "--emit-def", "-o", "ext.c", "ext.qq")
    invoke(cc, "-std=c11", "-O2", "-shared", "ext.c", "provider.c", "ext.def", "-o", "ext.dll")
    print("PASS Windows C and C++ declarations, plain DLL, DEF, and static links")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / ("qq.exe" if os.name == "nt" else "qq"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-win-names-") as tmp:
        root = Path(tmp).resolve()
        settings = dict(os.environ, QQ_HOME=str(root / "home"), QQ_STD=str(ROOT / "std"),
                        QQ_CACHE_DIR=str(root / "checks"), QQ_CACHE=str(root / "cache"))
        check(root, args.qq.resolve(strict=True), settings)


if __name__ == "__main__":
    main()
