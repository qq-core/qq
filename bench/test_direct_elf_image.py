#!/usr/bin/env python3
"""Link, verify and run x86-64, AArch64 and RV64 ELF images with C imports."""

import argparse
import ctypes
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

from direct_host import direct_runner, require_output, strace_can_trace, verified_artifact
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
LOADERS = {
    "x86_64-linux": "/lib64/ld-linux-x86-64.so.2",
    "aarch64-linux": "/lib/ld-linux-aarch64.so.1",
    "riscv64-linux": "/lib/ld-linux-riscv64-lp64d.so.1",
}
TARGETS = tuple(LOADERS)
VERSION_LIBRARY = "libqq_elf_versions.so.1"
SYSTEM_CLIENT = r'''extern struct ssl_method_st
extern struct ssl_ctx_st
extern TLS_method() const *ssl_method_st uses io mem
extern SSL_CTX_new(method const *ssl_method_st) *ssl_ctx_st uses io mem
extern SSL_CTX_free(context *ssl_ctx_st) uses io mem
extern OPENSSL_version_major() u32
extern sqlite3_libversion_number() i32
extern struct sqlite3
extern sqlite3_open(path const *byte,db **sqlite3) i32 uses io mem
extern sqlite3_close(db *sqlite3) i32 uses io mem
extern sqlite3_exec(db *sqlite3,s const *byte,cb fn(*uint,i32,**byte,**byte) i32,p *uint,err **byte) i32 uses io mem
extern "abs" magnitude(x i32) i32
extern "puts" buffered(s const *byte) i32 uses io mem

row(index *uint,n i32,values,names **byte) i32 uses mem:
 if n!=1||**names!='n': return 1
 divisors uint[3]=[1,0,2]
 *index=(**values-'0') as uint/divisors[*index]
 if *index==3: 1 else: 0

main() int uses io mem:
 if OPENSSL_version_major()!=3: return 1
 ctx=SSL_CTX_new(TLS_method())
 if ctx==0 as *ssl_ctx_st: return 2
 defer: SSL_CTX_free(ctx)
 if sqlite3_libversion_number()<3000000||magnitude(-42)!=42: return 3
 db=0 as *sqlite3
 if sqlite3_open(":memory:\0".ptr,&db)!=0: return 4
 result=args_len()-1
 rc=sqlite3_exec(db,"select 6 as n\0".ptr,row,&result,0 as **byte)
 if sqlite3_close(db)!=0: return 5
 // A nonzero callback result requests SQLITE_ABORT.
 if args_len()==3:
  if rc!=4||result!=3: return 6
 elif rc!=0||result!=6: return 7
 if buffered("direct libraries ok\0".ptr)<0: return 8
 0
'''


def _require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def _run(args, settings, expected=0):
    result = subprocess.run(args, env=settings, capture_output=True, timeout=60)
    _require(result.returncode == expected, (args, result.returncode, result.stdout, result.stderr))
    return result.stdout


def dynamic_runner(target, root, sysroot=None, libdir=None):
    prefix = direct_runner(target, root)
    loader = LOADERS[target]
    if prefix == ():
        return prefix if Path(loader).is_file() else None
    if prefix is None or target == "x86_64-linux":
        return None
    triplet = target + "-gnu"
    sysroot = (sysroot or Path("/usr") / triplet).resolve()
    dirs = (libdir.resolve(),) if libdir else (
        sysroot / "lib", sysroot / "lib" / triplet, sysroot / "usr/lib" / triplet, Path("/usr/lib") / triplet,
    )
    library = next((path for path in dirs if (path / "libsqlite3.so.0").is_file()), None)
    if (sysroot / loader.lstrip("/")).is_file() and library is not None:
        return (*prefix, "-L", str(sysroot), "-E", f"LD_LIBRARY_PATH={library}")
    if libdir:
        raise AssertionError(f"{target} loader or SQLite is missing in {sysroot} and {dirs}")
    return None


def _section_header(data, section):
    sh, = struct.unpack_from("<Q", data, 40)
    step, count, names = struct.unpack_from("<HHH", data, 58)
    strings, = struct.unpack_from("<Q", data, sh + names * step + 24)
    for slot in range(sh, sh + step * count, step):
        name = strings + struct.unpack_from("<I", data, slot)[0]
        if data[name:data.index(0, name)] == section:
            return slot
    raise AssertionError(f"Missing section {section!r}")


def _section_offset(data, section):
    return struct.unpack_from("<Q", data, _section_header(data, section) + 24)[0]


def _needed(report):
    return [row.split("[", 1)[1].split("]", 1)[0] for row in report.splitlines() if "(NEEDED)" in row]


def _callback_runs(exe, settings, release):
    # SQLite passes the argument count minus one back to qq through its context pointer.
    line = next(i for i, row in enumerate(SYSTEM_CLIENT.splitlines(), 1) if "divisors[" in row)
    for count in range(4):
        result = subprocess.run([exe] + ["x"] * count, env=settings, capture_output=True, timeout=30)
        if count in (0, 2):
            require_output(exe.name, result.returncode, result.stdout, result.stderr, b"direct libraries ok\n")
            continue
        code, reason = ("10", "div0") if count == 1 else ("05", "bounds")
        detail = f" ({reason}) at main.qq:{line}" if release else ""
        expected = f"qq trap 0x{code}{detail}\n".encode()
        _require((result.returncode, result.stdout, result.stderr) == (1, b"", expected), (expected, result))


def _system_imports(qq, host, work, settings):
    """Short library names must work without the development symlinks."""
    source, exe, receipt = work / "main.qq", work / "client", work / "receipt.json"
    source.write_text(SYSTEM_CLIENT, encoding="ascii")
    names = ["libssl.so.3", "libcrypto.so.3", "libsqlite3.so.0"]
    live = Path(LOADERS[host]).is_file()
    try:
        for name in names:
            ctypes.CDLL(name)
    except OSError:
        live = False
    # An empty PATH alone cannot detect a compiler helper invoked by absolute path.
    trace = work / "build.trace"
    prefix = []
    tracer = shutil.which("strace")
    if tracer and strace_can_trace(tracer):
        prefix = [Path(tracer).resolve(), "-qq", "-f", "-e", "trace=execve,execveat",
                  "-e", "signal=none", "-o", trace]

    def build(flags, *options):
        _run([*prefix, qq, "build", "-t", host, "--strict-borrows", *flags, "-o", exe, *options, source], settings)
        if prefix:
            calls = trace.read_text().splitlines()
            _require(len(calls) == 1 and "execve(" in calls[0], (host, flags, calls))

    for flags in ([], ["--release"]):
        build(flags, *(f"-l{name}" for name in names))
        exact = exe.read_bytes()
        build(flags, "--verify-output", "--receipt", receipt, "-lssl", "-lcrypto", "-lsqlite3")
        verified_artifact(receipt.read_bytes(), exe, host, bool(flags))
        _require(exe.read_bytes() == exact, (host, flags, "short names differ from explicit runtime names"))
        if readelf := shutil.which("readelf"):
            needed = _needed(_run([readelf, "-Wd", exe], settings).decode())
            _require(needed == [*names, "libm.so.6", "libc.so.6"], (host, needed))
        if live:
            _callback_runs(exe, settings, bool(flags))
    if prefix:
        print(f"PASS {host} each direct link executed only qq")
    else:
        print(f"SKIP {host} compiler process check requires working strace")
    print(f"PASS {host} OpenSSL 3, SQLite and libc import names in both profiles")
    if live:
        print(f"PASS {host} SQLite callback return values, division and bounds traps in both profiles")
    else:
        print(f"SKIP {host} live callback checks require the host loader and runtime libraries")


def _inspect(exe, target, settings, environment=False, versioned=False):
    if readelf := shutil.which("readelf"):
        report = _run([readelf, "-W", "-l", "-d", "-r", "-s", "-S", "-V", exe], settings).decode()
        for name in ("GNU_RELRO", "BIND_NOW", ".dynsym", ".dynstr", ".hash", ".rela.plt", ".got.plt"):
            _require(name in report, (target, name, report))
        needed = _needed(report)
        libraries = ["libc.so.6", "libm.so.6", "libsqlite3.so.0"]
        if versioned:
            libraries.append(VERSION_LIBRARY)
            glibc = "GLIBC_2.17" if target == "aarch64-linux" else "GLIBC_2.2.5"
            versions = ("abs@QQ_2", "qq_elf_version_marker@QQ_1", f"cos@{glibc}", f"exit@{glibc}",
                        f"__libc_start_main@{glibc}", "VERSYM")
            for value in versions:
                _require(value in report, (target, value, report))
            groups = next(row.split()[-1] for row in report.splitlines() if "(VERNEEDNUM)" in row)
            _require(groups == "3", (target, groups, report))
        _require(sorted(needed) == sorted(libraries), (target, needed))
        symbols = {row.split()[4].split("@", 1)[0] for row in report.splitlines() if "JUMP_SLOT" in row}
        _require({"abs", "cos", "sqlite3_libversion_number"} <= symbols, (target, symbols))
        bindings = [row.split()[4] for row in report.splitlines() if "GLOB_DAT" in row]
        _require(bindings == (["__environ"] if environment else []), (target, bindings))
    tool = _objdump_cmd()
    if Path(tool).name.startswith("llvm-objdump"):
        dump = _run([tool, "-d", "--section=.plt", exe], settings)
        mnemonic = {"x86_64-linux": b"jmp", "aarch64-linux": b"adrp", "riscv64-linux": b"auipc"}
        _require(mnemonic[target] in dump, (target, dump))


def _version_cases(generator, target, work, settings, runner):
    good = work / f"{target}-versioned"
    _run([generator, target, good, "versioned"], settings)
    good.chmod(0o700)
    _inspect(good, target, settings, environment=True, versioned=True)
    data = good.read_bytes()
    sym = _section_offset(data, b".gnu.version")
    # The two libc symbols share a version record while libm has its own.
    entry, _, cosine, _, start, _, exit_, environ = struct.unpack_from("<8H", data, sym)
    _require(
        entry == 0 and environ == 1 and start == exit_ and start >= 2 and start != cosine,
        (target, entry, environ, start, exit_, cosine),
    )
    need = _section_offset(data, b".gnu.version_r")
    header = _section_header(data, b".gnu.version_r")
    dynamic, length = struct.unpack_from("<QQ", data, _section_header(data, b".dynamic") + 24)
    versym = next(at for at in range(dynamic, dynamic + length, 16)
                  if struct.unpack_from("<Q", data, at)[0] == 0x6FFFFFF0)
    malformed = work / f"{target}-bad-version"
    cases = ((sym, 1, b"version symbol table"), (sym + 3, 0x80, b"import version index"),
             (need + 4, 1, b"version requirement"), (need + 8, 1, b"version requirement"),
             (need + 12, 1, b"version requirement"), (need + 16, 1, b"auxiliary version"),
             (need + 20, 1, b"auxiliary version"), (need + 28, 1, b"auxiliary version"),
             (header + 40, 1, b".gnu.version_r header"), (versym + 8, 1, b"dynamic tag or value"))
    def reject(changed, reason):
        malformed.write_bytes(changed)
        result = subprocess.run([generator, target, malformed, "verify"], env=settings, capture_output=True, timeout=20)
        _require(result.returncode == 1 and reason in result.stderr, (target, result))

    for at, mask, reason in cases:
        changed = bytearray(data)
        changed[at] ^= mask
        reject(changed, reason)
    libm = need + struct.unpack_from("<I", data, need + 12)[0]
    libc = libm + struct.unpack_from("<I", data, libm + 12)[0]
    # These providers name the same version, but their string entries are distinct.
    changed = bytearray(data)
    changed[libc + 24:libc + 28] = data[libm + 24:libm + 28]
    reject(changed, b"auxiliary version")
    cc = shutil.which(f"{target}-gnu-gcc")
    clang = shutil.which("clang")
    if runner is None or (not cc and (not clang or not shutil.which("ld.lld"))):
        print(f"PASS {target} version tables and verifier rejection, SKIP execution without loader or fixture compiler")
        return
    commands = [cc] if cc else [clang, f"--target={target}-gnu", "-fuse-ld=lld"]
    directory = work / f"{target}-versions"
    directory.mkdir()
    source = directory / "versions.c"
    source.write_text('int old_abs(int n) { return -n - 1; }\n'
                      'int new_abs(int n) { return -n; }\n'
                      'int qq_elf_version_marker(void) { return 0; }\n'
                      '__asm__(".symver old_abs,abs@QQ_1");\n'
                      '__asm__(".symver new_abs,abs@@QQ_2");\n', encoding="ascii")
    layout = directory / "versions.map"
    layout.write_text("QQ_1 { global: qq_elf_version_marker; };\nQQ_2 {};\n", encoding="ascii")
    library = directory / VERSION_LIBRARY
    # The C driver builds the provider only. Both consumers come from the ELF writer.
    _run([*commands, "-shared", "-fPIC", "-nostdlib", f"-Wl,-soname,{VERSION_LIBRARY}",
          f"-Wl,--version-script={layout}", "-o", library, source], None)
    plain = work / f"{target}-unversioned"
    _run([generator, target, plain, "unversioned"], settings)
    plain.chmod(0o700)
    execution = settings
    if runner:
        flag, existing = runner[-1].split("=", 1)
        _require(flag == "LD_LIBRARY_PATH", runner)
        runner = (*runner[:-1], f"LD_LIBRARY_PATH={directory}:{existing}")
    else:
        execution = dict(settings, LD_LIBRARY_PATH=str(directory))
    _run([*runner, plain], execution, expected=1)
    _run([*runner, good], execution)
    print(f"PASS {target} default symbol version and eleven verifier rejection cases")


def _arm_plt(data, reject):
    # GNU debuggers derive each label from the relocation index, even with eager binding.
    header = _section_header(data, b".plt")
    plt, size = struct.unpack_from("<QQ", data, header + 24)
    text, length = struct.unpack_from("<QQ", data, _section_header(data, b".text") + 24)
    calls = []
    for pc in range(text, text + length, 4):
        word, = struct.unpack_from("<I", data, pc)
        if word & 0xfc000000 == 0x94000000:
            calls.append((pc, word))
    targets = [pc + (word & 0x3ffffff) * 4 for pc, word in calls]
    _require(targets == [plt + 32, plt + 48, plt + 64], ("AArch64 PLT entries", plt, targets))
    reject(header + 48, 16 ^ 4, b"misaligned")
    reject(plt, 1, b"PLT header")
    reject(plt + 44, 1, b"PLT stub")
    pc, original = calls[0]
    for dest in (plt, plt + 44, plt + size):
        for op in (0x14000000, 0x94000000):
            reject(pc, original ^ (op | ((dest - pc) // 4)), b"direct branch target out of bounds")


def _exercise(generator, target, args, work, settings):
    exe = work / target
    _run([generator, target, exe], settings)
    exe.chmod(0o700)
    _inspect(exe, target, settings)
    data = exe.read_bytes()
    malformed = work / f"{target}-invalid"

    def reject(offset, mask, reason, image=data):
        changed = bytearray(image)
        word, = struct.unpack_from("<I", image, offset)
        struct.pack_into("<I", changed, offset, word ^ mask)
        malformed.write_bytes(changed)
        result = subprocess.run([generator, target, malformed, "verify"], env=settings, capture_output=True, timeout=20)
        _require(result.returncode == 1 and reason in result.stderr, (target, offset, result))

    slot = _section_offset(data, b".rela.plt")
    reject(slot, 8, b"jump slot relocation")
    if target == "aarch64-linux":
        _arm_plt(data, reject)
    with_env = None
    if target == "riscv64-linux":
        _require(struct.unpack_from("<I", data, 48)[0] == 4, "ELF flags differ from EF_RISCV_FLOAT_ABI_DOUBLE")
        _require(struct.unpack_from("<I", data, slot + 8)[0] == 5, "expected R_RISCV_JUMP_SLOT")
        reject(48, 4, b"double-float ABI")
        reject(slot + 8, 2, b"jump slot relocation")
        reject(_section_offset(data, b".plt") + 8, 0x80, b"PLT stub")
        # Move the fixture's first JALR four bytes into the PLT slot, then try a tail jump.
        text = _section_offset(data, b".text")
        call = next(i for i in range(text, slot, 4) if struct.unpack_from("<I", data, i)[0] & 0xfffff == 0x80e7)
        reject(call + 2, 0x40, b"direct JALR target out of bounds")
        reject(call, 0x80, b"direct JALR target out of bounds")
    else:
        with_env = work / f"{target}-environment"
        _run([generator, target, with_env, "environment"], settings)
        with_env.chmod(0o700)
        _inspect(with_env, target, settings, environment=True)
        image = with_env.read_bytes()
        rela = _section_offset(image, b".rela.dyn")
        reject(rela + 16, 1, b"environment relocation", image)
        got = _section_offset(image, b".got")
        reject(got, 1, b"environment slot", image)
    arch = target.split("-")[0]
    runner = dynamic_runner(target, ROOT, getattr(args, arch + "_sysroot", None), getattr(args, arch + "_libs", None))
    if target != "riscv64-linux":
        _version_cases(generator, target, work, settings, runner)
    if runner is None:
        print(f"PASS {target} ELF inspection and verifier rejection, SKIP execution without a hosted runner")
        return
    _run([*runner, exe], settings)
    if with_env is not None:
        _run([*runner, with_env], settings)
        print(f"PASS {target} dynamic loader filled the environment GOT slot")
    print(f"PASS {target} ELF inspection, verifier rejection, and live libc, libm and SQLite calls")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    for arch in ("aarch64", "riscv64"):
        parser.add_argument(f"--{arch}-sysroot", type=Path)
        parser.add_argument(f"--{arch}-libs", type=Path)
    args = parser.parse_args()
    host = next((target for target in TARGETS if direct_runner(target, ROOT) == ()), None)
    if sys.platform != "linux" or host is None:
        print("SKIP direct ELF image test requires a supported Linux host")
        return
    with tempfile.TemporaryDirectory(prefix="qq-elf-image-") as temp:
        work = Path(temp).resolve()
        package = work / "selfhost"
        shutil.copytree(ROOT / "selfhost", package, symlinks=True)
        fixture = shutil.copy2(
            ROOT / "bench/fixtures/direct_elf_image.qq.in", package / "src/direct_elf_image.qq"
        )
        empty = work / "empty"
        empty.mkdir()
        settings = {"PATH": str(empty), "QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1", "LC_ALL": "C"}
        if host != "riscv64-linux":
            _system_imports(args.qq.resolve(), host, work, settings)
        generator = work / "emit-elf"
        flags = ("build", "--release", "-t", host, "--verify-output")
        _run([args.qq.resolve(), *flags, "-o", generator, fixture], settings)
        for target in TARGETS:
            _exercise(generator, target, args, work, settings)


if __name__ == "__main__":
    main()
