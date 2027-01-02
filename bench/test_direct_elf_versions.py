#!/usr/bin/env python3
"""Bind the default symbol version from the selected shared object."""

import argparse
from pathlib import Path
import shutil
import struct
import sys
import tempfile

from direct_host import direct_runner, verified_artifact
from test_direct_elf_image import LOADERS, _section_offset
from test_direct_elf_search import ROOT, TARGETS, require, run


# A dead declaration introduces QQ_1. Two live uses follow in reverse call order.
CLIENT = """\
extern qq_seed() i32
extern qq_number(n i32) i32
extern qq_marker() i32
extern qq_again() i32
extern qq_unused() i32
main() int uses mem: (qq_number(40)+qq_again()+qq_marker()) as int
test "versioned library": assert(qq_number(40)==42)
"""

PROVIDER = """\
int qq_seed(void) { return 1; }
int compat(int n) { return n + 1; }
int current(int n) { return n + 2; }
int qq_marker(void) { return 0; }
int qq_again(void) { return 0; }
int qq_unused(void) { return 3; }
__asm__(".symver compat,qq_number@QQ_1,remove");
__asm__(".symver current,qq_number@@QQ_2,remove");
"""
MAP = """\
QQ_1 { global: qq_seed; qq_marker; qq_again; };
QQ_2 {} QQ_1;
QQ_3 { global: qq_unused; } QQ_2;
"""


def provider(work, target, style, lib, source, layout=None, soname=None):
    c = work / (lib + ".c")
    c.write_text(source, encoding="ascii")
    path = work / f"lib{lib}.so"
    soname = soname or path.name + ".2"
    flags = []
    if layout:
        script = work / (lib + ".map")
        script.write_text(layout, encoding="ascii")
        flags.append(f"-Wl,--version-script={script}")
    run(["clang", f"--target={target}-gnu", "-fuse-ld=lld", "-nostdlib", "-shared", "-fPIC",
         f"-Wl,--hash-style={style}", f"-Wl,-soname,{soname}", *flags, "-o", path, c], work)
    data = bytearray(path.read_bytes())
    versions = _section_offset(data, b".gnu.version_d") if layout else None
    dynamic = _section_offset(data, b".dynamic")
    # The program headers and dynamic tags suffice even without a section table.
    struct.pack_into("<Q", data, 40, 0)
    struct.pack_into("<HHH", data, 58, 0, 0, 0)
    path.write_bytes(data)
    (work / soname).write_bytes(data)
    return path, versions, dynamic


def pack_versions(lib, offset):
    # Group the four headers, then store BASE and one shared QQ_3 -> QQ_2 -> QQ_1 list.
    original = lib.read_bytes()
    data = bytearray(original)
    at = offset
    for i, (count, slot) in enumerate(((1, 0), (1, 3), (2, 2), (3, 1))):
        rev, flags, index, _, digest, aux, step = struct.unpack_from("<HHHHIII", original, at)
        name, = struct.unpack_from("<I", original, at + aux)
        head = offset + 20 * i
        pos = offset + 80 + 8 * slot
        struct.pack_into("<HHHHIII", data, head, rev, flags, index, count, digest, pos - head, 20 if i < 3 else 0)
        struct.pack_into("<II", data, pos, name, 8 if count > 1 else 0)
        at += step
    lib.write_bytes(data)
    (lib.parent / (lib.name + ".2")).write_bytes(data)
    return name  # Last definition, QQ_3.


def invalid_versions(qq, target, work, settings, lib, offset, dynamic, label):
    original = lib.read_bytes()
    source = work / "versions.qq"
    source.write_text("extern qq_marker() i32\nextern qq_unused() i32\n"
                      "main() int uses mem: (qq_marker()+qq_unused()) as int\n", encoding="ascii")
    binary = work / "invalid"
    receipt = work / "invalid.json"
    # Follow vd_next from the base record to the version of qq_marker.
    record = offset + struct.unpack_from("<I", original, offset + 16)[0]
    aux = record + struct.unpack_from("<I", original, record + 12)[0]
    # QQ_3 cannot declare a different length for its shared QQ_2 suffix.
    shared_count = offset + 3 * 20 + 6
    # End DT_STRSZ just before the QQ_3 terminator. A shared page may
    # contain that byte, but the version name must fit the string table.
    size = next(p + 8 for p in range(dynamic, len(original), 16) if struct.unpack_from("<Q", original, p)[0] == 10)
    for field, fmt, value in ((size, "<Q", label + len("QQ_3")), (record + 8, "<I", 0),
                              (record + 12, "<I", 0xFFFFFFFF),
                              (record + 16, "<I", 4), (aux + 4, "<I", 0xFFFF), (shared_count, "<H", 4)):
        data = bytearray(original)
        struct.pack_into(fmt, data, field, value)
        lib.write_bytes(data)
        result = run([qq, "build", "-t", target, "--verify-output", "--receipt", receipt,
                      "-L", work, "-lchoice", "-o", binary, source], work, settings, status=1)
        require(b"invalid ELF symbol or version table" in result.stderr, result.stderr)
        require(not binary.exists() and not receipt.exists(), field)
    lib.write_bytes(original)


def unused_startup(qq, target, work, settings):
    # This link-only provider defines a name used by the runtime entry point.
    provider(work, target, "gnu", "startup", "int __libc_start_main(void) { return 0; }\n",
             "EXTRA { global: __libc_start_main; };\n")
    source = work / "entry.qq"
    output = work / "entry"
    source.write_text(CLIENT + 'extern "__libc_start_main" dead_start() i32\n', encoding="ascii")
    run([qq, "build", "-t", target, "--verify-output", "-L", work, "-lstartup", "-lchoice",
         "-o", output, source], work, settings)
    rows = run(["readelf", "-WdrV", output], work).stdout
    require(b"__libc_start_main" in rows and b"EXTRA" not in rows and b"qq_number@QQ_2" in rows, rows)


def exercise(qq, target, work, sysroot):
    work.mkdir()
    source = work / "main.qq"
    source.write_text(CLIENT, encoding="ascii")
    empty = work / "empty"
    empty.mkdir()
    settings = {"PATH": str(empty), "QQ_STD": str(ROOT / "std"), "LC_ALL": "C",
                "QQ_HOME": str(work / "home"), "TMPDIR": str(work)}
    prefix = direct_runner(target, ROOT, test_driver=True)
    launch = dict(settings)
    sysroot = (sysroot or Path("/usr") / (target + "-gnu")).resolve() if prefix else Path("/")
    if prefix is None or not (sysroot / LOADERS[target].lstrip("/")).is_file():
        prefix = None
    elif prefix:
        launch.update(QEMU_LD_PREFIX=str(sysroot), QEMU_SET_ENV=f"LD_LIBRARY_PATH={work}")
    else:
        launch["LD_LIBRARY_PATH"] = str(work)

    def checked(label, flags, expected, version, release, runtime=None):
        binary = work / label
        receipt = work / (label + ".json")
        build = [qq, "build", "-t", target, *flags, "-o", binary, source]
        if release:
            build.insert(2, "--release")
        run([*build, "--verify-output", "--receipt", receipt], work, settings)
        verified_artifact(receipt.read_bytes(), binary, target, release)
        report = run(["readelf", "-WdrV", "--dyn-syms", binary], work).stdout.decode()
        slots = {row.split()[4] for row in report.splitlines() if "JUMP_SLOT" in row}
        require(("qq_number@" + version if version else "qq_number") in slots, report)
        marker = "QQ_2" if label == "shared-label" else "QQ_1"
        require(f"qq_marker@{marker}" in slots and "qq_seed" not in report, report)
        require("qq_again@QQ_1" in slots and report.count("Name: QQ_1 ") == 1, report)
        require("qq_unused" not in report and "QQ_3" not in report, report)
        if label == "shared-label":
            require(report.count("Name: QQ_2 ") == 2, report)
        if runtime:
            needed = [row.split("[")[1].split("]")[0] for row in report.splitlines() if "(NEEDED)" in row]
            explicit = ["libsimple.so.2"] if "-lsimple" in flags else []
            require(needed == [*explicit, "libm.so.6", "libc.so.6"], report)
        else:
            require(report.count("Shared library: [libchoice.so.2]") == 1, report)
        if prefix is not None:
            run([*prefix, binary], work, runtime or launch, expected)
        if release:
            verified = binary.read_bytes()
            binary.unlink()
            run(build, work, settings)
            require(binary.read_bytes() == verified, (target, label, "ordinary release changed image"))

    def rejected(flags):
        binary, receipt = work / "bad-call", work / "bad-call.json"
        bad = [qq, "build", "-t", target, *flags, "-o", binary, source]
        for options in (["--release"], ["--verify-output", "--receipt", receipt]):
            result = run([*bad, *options], work, settings, 1)
            require(result.stderr.startswith(b"qq: "), result.stderr)
            require(not binary.exists() and not receipt.exists(), (target, flags))

    flags = ["-L", work, "-lchoice", "-lchoice"]
    provider(work, target, "both", "simple", "int qq_number(int n) { return n + 5; }\n")
    for style in ("gnu", "sysv", "both"):
        lib, versions, dynamic = provider(work, target, style, "choice", PROVIDER, MAP)
        for release in (False, True):
            checked(f"{style}-{release}", flags, 42, "QQ_2", release)
        # An unversioned definition in the first provider takes precedence.
        checked(style + "-shadow", ["-lsimple", *flags], 45, "", True)
        if style != "both":
            storage = "int" if style == "gnu" else "_Thread_local int"
            provider(work, target, style, "data", f"{storage} qq_number;\n", "OBJECTS { global: qq_number; };\n")
            checked(style + "-function-first", [*flags, "-ldata"], 42, "QQ_2", True)
            rejected(["-ldata", *flags])
    # Assembly labels can omit .type for both functions and storage.
    add = {
        "x86_64-linux": "leal 5(%rdi), %eax",
        "aarch64-linux": "add w0, w0, #5",
        "riscv64-linux": "addiw a0, a0, 5",
    }[target]
    for section, body in (("text", add + r"\nret"), ("data", ".long 45"), ("bss", ".zero 4")):
        asm = rf'__asm__(".{section}\n.globl qq_number\nqq_number:\n{body}");'
        provider(work, target, "both", "assembly", asm)
        if section == "text":
            checked("assembly", ["-lassembly", *flags], 45, "", True)
        else:
            checked("assembly-" + section, [*flags, "-lassembly"], 42, "QQ_2", True)
            rejected(["-lassembly", *flags])
    # Resolve an earlier single-@ definition only for a matching reference.
    # Version index two can also match an unversioned import.
    for version in ("EARLY", "QQ_2"):
        provider(work, target, "gnu", "data",
                 f'int old, qq_unused;\n__asm__(".symver old,qq_number@{version}");\n', version + " {};\n")
        if version == "EARLY":
            checked("data-alias", ["-ldata", *flags], 42, "QQ_2", True)
            rejected(["-ldata", "-lsimple", *flags])
        else:
            rejected(["-ldata", *flags])
    provider(work, target, "sysv", "early",
             'int early(int n) { return n + 7; }\n__asm__(".symver early,qq_number@QQ_2");\n', "QQ_2 {};\n")
    checked("first-alias", ["-learly", "-ldata", *flags], 47, "QQ_2", True)
    # Replace the same SONAME without changing the client or the build flags.
    indirect = ('static int add(int n) { return n + 5; }\n'
                'static int (*resolve(void))(int) { return add; }\n'
                'int qq_number(int) __attribute__((ifunc("resolve")));\n')
    for i in range(2):
        provider(work, target, "gnu", "data", indirect)
        checked(f"ifunc-{i}", ["-ldata", *flags], 45, "", True)
        if i == 0:
            provider(work, target, "gnu", "data", "int qq_number;\n")
            rejected(["-ldata", *flags])
    label = pack_versions(lib, versions)
    checked("packed", flags, 42, "QQ_2", True)
    invalid_versions(qq, target, work, settings, lib, versions, dynamic, label)
    unused_startup(qq, target, work, settings)
    # A single-at compatibility alias does not supply the default definition.
    provider(work, target, "gnu", "legacy",
             'int old(int n) { return n + 7; }\n__asm__(".symver old,qq_number@EARLY");\n', "EARLY {};\n")
    checked("legacy-first", ["-llegacy", *flags], 42, "QQ_2", True)
    # The two SONAMEs use the same version label for different symbols.
    provider(work, target, "gnu", "second", "int qq_marker(void) { return 0; }\n",
             "QQ_2 { global: qq_marker; };\n")
    checked("shared-label", ["-lsecond", *flags], 42, "QQ_2", True)
    # Only the client loader sees this stand-in for the implicit math library.
    runtime = work / "runtime"
    runtime.mkdir()
    provider(runtime, target, "gnu", "math", "int qq_number;\n", soname="libm.so.6")
    rejected(["-L", runtime])
    provider(runtime, target, "gnu", "math", PROVIDER, MAP, soname="libm.so.6")
    path = f"{runtime}:{work}"
    loader = dict(launch, QEMU_SET_ENV=f"LD_LIBRARY_PATH={path}") if prefix else dict(launch, LD_LIBRARY_PATH=path)
    # A matching filename with a different SONAME cannot describe this dependency.
    other = work / "other"
    other.mkdir()
    shutil.copyfile(work / "libsimple.so", other / "libm.so.6")
    checked("implicit", ["-L", other, "-L", runtime], 42, "QQ_2", True, loader)
    checked("literal-runtime", ["-L", runtime, "-llibm.so"], 42, "QQ_2", True, loader)
    checked("implicit-shadow", ["-L", work, "-lsimple", "-L", runtime], 45, "", True, loader)
    # Looking up a dead declaration must leave a static executable byte-for-byte unchanged.
    dead = work / "dead.qq"
    dead.write_text("extern qq_number(n i32) i32\nmain() int: 0\n", encoding="ascii")
    for name, args in (("static", []), ("unused", ["-L", runtime])):
        run([qq, "build", "-t", target, "--verify-output", *args, "-o", work / name, dead], work, settings)
    require((work / "static").read_bytes() == (work / "unused").read_bytes(), (target, "unused library"))
    manifest = work / "qq.toml"
    manifest.write_text('name = "client"\n[link]\nsearch = ["other", "runtime"]\n', encoding="ascii")
    checked("project", [], 42, "QQ_2", True, loader)
    require((work / "project").read_bytes() == (work / "implicit").read_bytes(), (target, "project search"))
    manifest.write_text('name = "client"\n[link]\nlibs = ["choice"]\nsearch = ["."]\n', encoding="ascii")
    checked("package", [], 42, "QQ_2", True)
    if prefix == ():
        result = run([qq, "test", "-t", target, "--verify-output", source], work, launch)
        require(b"1 passed, 0 failed" in result.stdout, result.stdout)
    # A version label can cross several read windows. Replace it under the same SONAME.
    version = "QQ_" + "X" * 4096
    provider(work, target, "gnu", "choice", PROVIDER.replace("QQ_2", version), MAP.replace("QQ_2", version))
    checked("replaced", [], 42, version, True)
    print(f"PASS {target} GNU and System V version selection, provider order, package and rebuild"
          + (" (inspection only)" if prefix is None else " with execution"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--target", choices=TARGETS, action="append")
    for arch in ("aarch64", "riscv64"):
        parser.add_argument(f"--{arch}-sysroot", type=Path)
    args = parser.parse_args()
    if sys.platform != "linux" or not all(shutil.which(tool) for tool in ("clang", "ld.lld", "readelf")):
        print("SKIP ELF version fixtures need Linux, readelf, Clang and LLD")
        return
    with tempfile.TemporaryDirectory(prefix="qq-elf-versions-") as directory:
        for target in dict.fromkeys(args.target or TARGETS):
            exercise(args.qq.resolve(), target, Path(directory).resolve() / target,
                     getattr(args, f"{target.partition('-')[0]}_sysroot", None))


if __name__ == "__main__":
    main()
