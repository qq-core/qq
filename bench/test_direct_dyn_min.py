#!/usr/bin/env python3
"""Verify and run direct ELF64 C imports without a compiler or linker on PATH."""

import argparse
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

from direct_host import direct_runner, verified_artifact
from test_direct_elf_image import dynamic_runner
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
MACHINES = {"x86_64-linux": 62, "aarch64-linux": 183}
INIT_SONAME = "libqq_manifest_init.so"
INIT_OUTPUT = b"manifest-constructor\n"
INIT_SOURCE = r'''#include <unistd.h>

__attribute__((constructor)) static void init(void) {
    static const char marker[] = "manifest-constructor\n";
    if (write(1, marker, sizeof(marker) - 1) != sizeof(marker) - 1) _exit(1);
}
'''
STATIC = """\
extern never_reached() i32
unused() i32 uses mem: never_reached()
struct Row: items i32[2]
mut calls uint=0
produce() Row uses state:
 calls++
 Row{}
main() int uses mem state:
 if sizeof(unused())!=4: return 1
 if produce().items.len!=2: return 2
 if calls==1: 0 else: 3
"""
HASH_CARRY = """\
extern hxxyiciz() i32
extern abs(n i32) i32
main() int uses mem: hxxyiciz() as int+abs(-7) as int
"""
SQLITE_VERSION = "extern sqlite3_libversion_number() i32\n"
LINK_TEST = """\
test "explicit SQLite library":
 assert(sqlite3_libversion_number()>=3000000)
"""
SOURCE = r'''extern struct sqlite3
extern sqlite3_open(path const *byte,db **sqlite3) i32 uses io mem
extern sqlite3_close(db *sqlite3) i32 uses io mem
extern sqlite3_exec(db *sqlite3,s const *byte,cb fn(*uint,i32,**byte,**byte) i32,p *uint,err ***byte) i32 uses io mem
extern "abs" magnitude(x i32) i32
extern cos(x f64) f64
extern "puts" buffered(s const *byte) i32 uses io mem
extern never_reached() i32

row(out *uint,n i32,values,names **byte) i32 uses mem:
 if n!=1||**names!='n': return 1
 *out=*out*10+(**values-'0') as uint
 0

row_next(out *uint,n i32,values,names **byte) i32 uses mem:
 if n!=1||**names!='n': return 2
 *out=*out*10+((**values-'0') as uint)+1
 0

main() int uses io mem:
 if magnitude(-19)!=19||cos(0.0)!=1.0: return 1
 db=0 as *sqlite3
 if sqlite3_open(":memory:\0".ptr,&db)!=0: return 2
 rows uint=0
 rc=sqlite3_exec(db,"select 4 as n union all select 2\0".ptr,row,&rows,0 as ***byte)
 if rc!=0: return 3
 if sqlite3_exec(db,"select 3 as n\0".ptr,row_next,&rows,0 as ***byte)!=0: return 5
 if sqlite3_exec(db,"select 9 as n\0".ptr,row,&rows,0 as ***byte)!=0: return 6
 if sqlite3_close(db)!=0||rows!=4249: return 3
 if buffered("sqlite-callback-ok\0".ptr)<0: return 4
 0
'''


def _require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def run(command, *, cwd=None, settings=None):
    result = subprocess.run(command, cwd=cwd, env=settings, capture_output=True, timeout=45)
    if result.returncode:
        raise AssertionError((command, result.returncode, result.stdout, result.stderr))
    return result.stdout


def installed_library(qq, target, work, settings):
    # A glibc development install has a linker name. Runtime installs need only the SONAME.
    roots = (f"/lib/{target}-gnu", f"/usr/lib/{target}-gnu", "/lib64", "/usr/lib64", "/lib", "/usr/lib")
    for directory in roots:
        link = Path(directory) / "libresolv.so"
        runtime = link.with_name("libresolv.so.2")
        if link.is_file() and runtime.is_file() and link.samefile(runtime):
            break
    else:
        print(f"SKIP {target} installed SONAME needs the glibc resolver development symlink")
        return
    source, exe = work / "resolver.qq", work / "resolver"
    source.write_text('extern ns_get16(p const *byte) u32\n'
                      'main() int uses mem: (ns_get16("AZ".ptr)!=0x415a) as int\n', encoding="ascii")

    def check(flag, needed, *extra):
        run([qq, "build", "-t", target, "--verify-output", "--release", flag, *extra, "-o", exe, source],
            cwd=work, settings=settings)
        run([exe], cwd=work, settings=settings)
        image = exe.read_bytes()
        _require(needed.encode() + b"\0" in image, (target, flag, needed))
        return image

    image = check("-lresolv", runtime.name)
    if readelf := shutil.which("readelf"):
        report = run([readelf, "-Wdr", exe], settings={"LC_ALL": "C"})
        _require(b"[libresolv.so.2]" in report and b"ns_get16@GLIBC_" in report, report)
    _require(image == check("-lresolv", runtime.name, "-L", directory), "implicit library search changed the image")
    check("-llibresolv.so", link.name)
    source.write_text("main() int: 0\n", encoding="ascii")
    check("-lresolv", runtime.name)
    print(f"PASS {target} installed SONAME, explicit search and literal library name")


def native_versions(qq, target, work, settings):
    # On x86-64 glibc the compatibility version of realpath rejects a null destination.
    source, exe = work / "canonical.qq", work / "canonical"
    source.write_text(r'''extern realpath(path const *byte,buf *byte) *byte uses io mem
extern free(buf *byte) uses mem
main() int uses io mem:
 p=realpath("/.\0".ptr,0 as *byte)
 if p==0 as *byte: return 1
 defer: free(p)
 if *p!='/': return 2
 0
''', encoding="ascii")
    for flags in ((), ("--release", "-lc", "-L", work / "empty")):
        run([qq, "build", "-t", target, "--verify-output", *flags, "-o", exe, source], cwd=work, settings=settings)
        run([exe], cwd=work, settings=settings)
        if readelf := shutil.which("readelf"):
            report = run([readelf, "-Wr", exe], settings={"LC_ALL": "C"})
            _require(b"realpath@GLIBC_2.3 " in report, report)
    print(f"PASS {target} native libc default version with implicit and explicit linking")
    # A loader name alone cannot show that a library defines timezone ahead of libc.
    source.write_text("extern timezone() i32\nmain() int uses mem: (timezone()!=42) as int\n", encoding="ascii")
    output = work / "timezone"
    build = [qq, "build", "-t", target, "--verify-output", "-llibqq_clock.so.1", "-o", output, source]

    def rejected(flags):
        result = subprocess.run([*build, *flags], cwd=work, env=settings, capture_output=True, timeout=45)
        _require(result.returncode == 1 and not output.exists(), result)
        _require(b"ELF data symbol 'timezone' in 'libc.so.6' is not callable" in result.stderr, result.stderr)
        _require(b"-L" in result.stderr, result.stderr)

    rejected([])
    print(f"PASS {target} native data provider and library search diagnostic")
    if shutil.which("clang") and shutil.which("ld.lld"):
        from test_direct_elf_versions import provider

        # libc supplies the default version. Only a matching earlier function can satisfy it.
        for version in ("OTHER", "GLIBC_2.2.5"):
            provider(work, target, "gnu", "qq_clock",
                     f'int clock_value(void) {{ return 42; }}\n__asm__(".symver clock_value,timezone@{version}");\n',
                     version + " {};\n", "libqq_clock.so.1")
            if version == "OTHER":
                rejected(["-L", work])
        run([*build, "-L", work], cwd=work, settings=settings)
        run([output], cwd=work, settings=dict(settings, LD_LIBRARY_PATH=str(work)))
        print(f"PASS {target} matching function alias before the default data definition")


def inspect(path, target, dynamic, *, manifest_only=False):
    data = path.read_bytes()
    _require(data[:6] == b"\x7fELF\x02\x01", (target, "invalid ELF64 magic or byte order"))
    _require(struct.unpack_from("<H", data, 18)[0] == MACHINES[target], (target, "wrong ELF machine"))
    phoff, = struct.unpack_from("<Q", data, 32)
    size, count = struct.unpack_from("<HH", data, 54)
    kinds = {struct.unpack_from("<I", data, phoff + i * size)[0] for i in range(count)}
    _require(kinds & {2, 3} == ({2, 3} if dynamic else set()), (target, kinds))
    _require(b"never_reached\0" not in data, (target, "unreachable extern symbol was emitted"))
    if not dynamic:
        return
    if readelf := shutil.which("readelf"):
        report = run([readelf, "-WldrsS", path], settings={"LC_ALL": "C"}).decode()
        for name in ("GNU_RELRO", "BIND_NOW", ".dynsym", ".dynstr", ".rela.plt", ".got.plt"):
            _require(name in report, (target, name))
        _require(".hash" in report, (target, report))
        needed = [line.split("[", 1)[1].split("]", 1)[0] for line in report.splitlines() if "(NEEDED)" in line]
        relocs = {line.split()[4].partition("@")[0] for line in report.splitlines() if "JUMP_SLOT" in line}
        if manifest_only:
            _require(needed == [INIT_SONAME, "libm.so.6", "libc.so.6"], (target, needed))
            symbols = {"__libc_start_main"}
        else:
            _require(sorted(needed) == ["libc.so.6", "libm.so.6", "libsqlite3.so.0"], (target, needed))
            symbols = {"__libc_start_main", "abs", "cos", "puts", "sqlite3_open", "sqlite3_close", "sqlite3_exec"}
        _require(symbols <= relocs, (target, symbols - relocs))
    objdump = _objdump_cmd()
    if Path(objdump).name.startswith("llvm-objdump"):
        dump = run([objdump, "-d", "--section=.plt", path])
        _require((b"jmp" if target == "x86_64-linux" else b"adrp") in dump, (target, dump))


def exercise_manifest_only(qq, target, hosted, work, settings):
    project = work / "manifest-only"
    src = project / "src"
    src.mkdir(parents=True)
    (src / "main.qq").write_text("main() int uses io:\n puts(\"qq-main\")\n 0\n", encoding="utf-8")
    manifest = project / "qq.toml"
    package = 'name = "elf-manifest-init"\n'
    cmd = [qq, "build", "-t", target]
    ordinary = work / "manifest-plain"
    binary = work / "manifest-verified"
    receipt = work / "manifest-verified.json"
    verified = [*cmd, "--verify-output", "--receipt", receipt, "-o", binary]

    manifest.write_text(package, encoding="utf-8")
    run(verified, cwd=project, settings=settings)
    verified_artifact(receipt.read_bytes(), binary, target, False)
    inspect(binary, target, False)
    manifest.write_text(package + '[link]\nlibs = ["qq_manifest_init"]\n', encoding="utf-8")

    cc = shutil.which("cc" if hosted == () else f"{target}-gnu-gcc")
    execution = None
    if hosted is not None and cc:
        source = work / "manifest-init.c"
        source.write_text(INIT_SOURCE, encoding="utf-8")
        run([cc, "-O2", "-shared", "-fPIC", "-Wall", "-Wextra", "-Werror",
             f"-Wl,-soname,{INIT_SONAME}", "-o", work / INIT_SONAME, source], cwd=work)
        if hosted:
            execution = (*hosted, "-E", f"LD_LIBRARY_PATH={work}"), settings
        else:
            execution = (), dict(settings, LD_LIBRARY_PATH=str(work))
        runner, runtime_settings = execution
        output = run([*runner, binary], cwd=project, settings=runtime_settings)
        if output != b"qq-main\n":
            raise AssertionError((target, "static manifest control", output))
    for release, flags in ((False, ()), (True, ("--release",))):
        run([*cmd, *flags, "-o", ordinary], cwd=project, settings=settings)
        run([*verified, *flags], cwd=project, settings=settings)
        verified_artifact(receipt.read_bytes(), binary, target, release)
        if binary.read_bytes() != ordinary.read_bytes():
            raise AssertionError(f"{target} plain and verified manifest-only images differ")
        inspect(binary, target, True, manifest_only=True)
        mode = "release" if release else "checked"
        if execution is None:
            print(f"PASS {target} {mode} manifest-only ELF, SKIP constructor without a hosted runner and C compiler")
            continue
        runner, runtime_settings = execution
        output = run([*runner, binary], cwd=project, settings=runtime_settings)
        if output != INIT_OUTPUT + b"qq-main\n":
            raise AssertionError((target, mode, output))
        print(f"PASS {target} {mode} manifest-only ELF constructor and qq main")


def exercise(qq, target, args, work):
    empty = work / "empty"
    empty.mkdir()
    settings = {"PATH": str(empty), "QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1"}
    prefix = direct_runner(target, ROOT)
    hosted = dynamic_runner(target, ROOT, args.aarch64_sysroot, args.aarch64_libs)
    exercise_manifest_only(qq, target, hosted, work, settings)
    # A call inside sizeof must not even change the checked build's stack frame.
    src, exe = work / "layout.qq", work / "layout"
    images = []
    for operand in ("1 as i32", "abs(1)"):
        src.write_text(f"extern abs(n i32) i32\nmain() int uses mem: sizeof({operand}) as int-4\n", encoding="utf-8")
        run([qq, "build", "-t", target, "--verify-output", "-o", exe, src], cwd=work, settings=settings)
        images.append(exe.read_bytes())
    _require(images[0] == images[1], (target, "unevaluated call changed the static image"))
    if hosted == ():
        installed_library(qq, target, work, settings)
        if target == "x86_64-linux":
            native_versions(qq, target, work, settings)
    for dynamic, source, release in ((False, STATIC, True), (True, SOURCE, False), (True, SOURCE, True)):
        mode = "release" if release else "checked"
        name = f"dynamic-{mode}" if dynamic else "static"
        src, exe = work / f"{name}.qq", work / name
        src.write_text(source, encoding="utf-8")
        options = ("--release",) if release else ()
        libs = ("-lsqlite3", "-l", "m", "-lc") if dynamic else ()
        run([qq, "build", "-t", target, "--verify-output", *options, *libs, "-o", exe, src],
            cwd=work, settings=settings)
        inspect(exe, target, dynamic)
        runner = hosted if dynamic else prefix
        if runner is None:
            reason = "an executable runner with the target libraries" if dynamic else "an executable runner"
            print(f"PASS {target} {name} ELF inspection, SKIP execution without {reason}")
            continue
        output = run([*runner, exe], cwd=work, settings=settings)
        _require(output == (b"sqlite-callback-ok\n" if dynamic else b""), (target, output))
        print(f"PASS {target} {name} ELF inspection and execution")

    # This name carries out of the low 32 bits during SysV hashing. Its
    # executable is a table-verification fixture and needs no test library.
    carry = work / "hash_carry.qq"
    carry.write_text(HASH_CARRY, encoding="utf-8")
    run([qq, "build", "-t", target, "--verify-output", "-o", work / "hash_carry", carry],
        cwd=work, settings=settings)

    if hosted == ():
        test = work / "link_test.qq"
        test.write_text(SQLITE_VERSION + LINK_TEST, encoding="utf-8")
        output = run([qq, "test", "-t", target, "-lsqlite3", test], cwd=work, settings=settings)
        _require(b"1 passed, 0 failed" in output, (target, output))

    project = work / "package"
    project.mkdir()
    src = project / "src"
    src.mkdir()
    main = src / "main.qq"
    main.write_text(SQLITE_VERSION + SOURCE + "\n" + LINK_TEST, encoding="utf-8")
    manifest = project / "qq.toml"
    declared = 'name = "elf-demo"\n[link]\nlibs = ["sqlite3", "m", "c"]\n'
    manifest.write_text(declared, encoding="utf-8")
    exe = work / "manifest-libs"
    cmd = [qq, "build", "-t", target, "--verify-output", "-o", exe]
    run(cmd, cwd=project, settings=settings)
    inspect(exe, target, True)
    if hosted is not None:
        output = run([*hosted, exe], cwd=project, settings=settings)
        _require(output == b"sqlite-callback-ok\n", (target, output))
    if hosted == ():
        output = run([qq, "test", "-t", target], cwd=project, settings=settings)
        _require(b"1 passed, 0 failed" in output, (target, output))
    exe.unlink()
    manifest.write_text(declared + 'pkg_config = ["qq-unsupported-direct-link"]\n', encoding="utf-8")
    bad = subprocess.run(cmd, cwd=project, env=settings, capture_output=True, timeout=45)
    _require(bad.returncode == 1 and b"direct Linux supports [link] libs" in bad.stderr, (target, bad))
    _require(not exe.exists(), (target, exe))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--target", choices=MACHINES, action="append")
    parser.add_argument("--aarch64-sysroot", type=Path, help="AArch64 glibc sysroot for qemu-aarch64 -L")
    parser.add_argument("--aarch64-libs", type=Path, help="directory containing the AArch64 libsqlite3.so.0")
    args = parser.parse_args()
    if sys.platform != "linux":
        print("SKIP the ELF64 runtime regression requires Linux")
        return
    with tempfile.TemporaryDirectory(prefix="qq-direct-elf64-") as directory:
        root = Path(directory).resolve()
        for target in dict.fromkeys(args.target or MACHINES):
            work = root / target
            work.mkdir()
            exercise(args.qq.resolve(), target, args, work)


if __name__ == "__main__":
    main()
