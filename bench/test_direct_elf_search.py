#!/usr/bin/env python3
"""Resolve explicit DSO search inputs and run the emitted ELF64 images."""

import argparse
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

from direct_host import direct_runner, verified_artifact
from test_direct_elf_image import LOADERS
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("x86_64-linux", "aarch64-linux")
LIB = "qq_elf_search"
LEAF = f"lib{LIB}.so"
CLI_NAME = "qq_elf_search-cli"
PKG_NAME = "libqq-elf-search-package.so.3"
SOURCE = f"""\
extern {LIB}() i32
main() int uses mem: {LIB}() as int
test "C library search": assert({LIB}()==73)
"""


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def run(cmd, cwd, settings=None, status=0):
    p = subprocess.run(cmd, cwd=cwd, env=settings, capture_output=True, timeout=60)
    require(p.returncode == status, (cmd, p.returncode, p.stdout, p.stderr))
    return p


def dso(clang, target, work, leaf, name, value, sectionless=False):
    leaf.parent.mkdir(exist_ok=True)
    # The C driver only builds the fixture. QQ receives the resulting file with PATH empty.
    source = work / "fixture.c"
    source.write_text(f"int {LIB}(void) {{ return {value}; }}\n", encoding="utf-8")
    soname = [] if name is None else [f"-Wl,-soname,{name}"]
    run([clang, f"--target={target}-gnu", "-fuse-ld=lld", "-nostdlib", "-shared", "-fPIC",
         *soname, "-o", leaf, source], work)
    if sectionless:
        data = bytearray(leaf.read_bytes())
        struct.pack_into("<Q", data, 40, 0)
        struct.pack_into("<HHH", data, 58, 0, 0, 0)
        leaf.write_bytes(data)


def corrupt_soname(source, dest):
    data = bytearray(source.read_bytes())
    headers, = struct.unpack_from("<Q", data, 32)
    stride, count = struct.unpack_from("<HH", data, 54)
    for i in range(count):
        kind, _, offset, _, _, size = struct.unpack_from("<IIQQQQ", data, headers + i * stride)
        if kind == 2:
            for pos in range(offset, offset + size, 16):
                tag, = struct.unpack_from("<Q", data, pos)
                if tag == 14:
                    struct.pack_into("<Q", data, pos + 8, (1 << 64) - 1)
                    dest.write_bytes(data)
                    return
    raise AssertionError("DSO fixture had no SONAME")


def dependency(qq, build, prefix, work, settings, launch, library):
    app = work / "app"
    provider = work / "provider"
    app.mkdir()
    (provider / "lib").mkdir(parents=True)
    (provider / "qq.toml").write_text(
        f'name = "provider"\nversion = "1.0.0"\n[link]\nlibs = ["{LIB}"]\nsearch = ["lib"]\n',
        encoding="utf-8")
    (provider / "lib.qq").write_text("value() i32: 1\n", encoding="utf-8")
    candidate = provider / "lib" / LEAF
    shutil.copyfile(library, candidate)
    manifest = app / "qq.toml"
    declarations = ('name = "app"\n[deps]\nprovider = { path = "../provider" }\n'
                    '[link]\nsearch = ["optional-libs"]\n')
    grant = '[allow-unsafe]\nprovider = ["extern"]\n'
    manifest.write_text(declarations + grant, encoding="utf-8")
    source = app / "main.qq"
    source.write_text(SOURCE, encoding="utf-8")
    run([qq, "sync", "--json"], app, settings)
    out = app / "linked"
    run([*build, "-o", out, source], app, settings)
    run([*prefix, out], app, launch, status=92)

    def rejects(message):
        failed = app / "failed"
        p = run([*build, "-o", failed, source], app, settings, status=1)
        require(message in p.stderr and not failed.exists(), p.stderr)

    manifest.write_text(declarations, encoding="utf-8")
    rejects(b"link_requires_extern:provider")
    manifest.write_text(declarations + grant, encoding="utf-8")
    candidate.unlink()
    candidate.symlink_to(library)
    rejects(b"expected a regular file in the package library directory")


def exercise(qq, clang, readelf, target, work, sysroot):
    prefix = direct_runner(target, ROOT, test_driver=True)
    if prefix is None or (not prefix and not Path(LOADERS[target]).is_file()):
        print(f"SKIP {target} needs a glibc runner")
        return False
    sysroot = (sysroot or Path("/usr") / (target + "-gnu")).resolve()
    if prefix and not (sysroot / LOADERS[target].lstrip("/")).is_file():
        print(f"SKIP {target} needs a glibc sysroot")
        return False
    work.mkdir()
    empty = work / "empty"
    empty.mkdir()
    runtime = work / "runtime"
    runtime.mkdir()
    source = work / "main.qq"
    source.write_text(SOURCE, encoding="utf-8")
    settings = {"PATH": str(empty), "QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1", "LC_ALL": "C",
                "QQ_HOME": str(work / "home"), "TMPDIR": str(work)}
    launch = dict(settings)
    if prefix:
        launch.update(QEMU_LD_PREFIX=str(sysroot), QEMU_SET_ENV=f"LD_LIBRARY_PATH={runtime}")
    else:
        launch["LD_LIBRARY_PATH"] = str(runtime)
    build = [qq, "build", "-t", target, "--verify-output", "--release"]
    plain = work / "plain.qq"
    plain.write_text("main() int: 0\n", encoding="utf-8")
    bare, searched = work / "plain", work / "plain-with-search"
    run([*build, "-o", bare, plain], work, settings)
    run([*build, "-L", empty, "-o", searched, plain], work, settings)
    require(bare.read_bytes() == searched.read_bytes(), "unused search path changed a static image")

    first = work / "cli libraries"
    package = work / "package-libs"
    wrong = work / "wrong"
    short = work / "elf32"
    dso(clang, target, work, first / LEAF, CLI_NAME, 73, sectionless=True)
    dso(clang, target, work, package / LEAF, PKG_NAME, 92)
    dso(clang, next(t for t in TARGETS if t != target), work, wrong / LEAF, CLI_NAME, 11)
    dso(clang, "i386-linux", work, short / LEAF, CLI_NAME, 12)
    shutil.copyfile(first / LEAF, runtime / CLI_NAME)
    shutil.copyfile(package / LEAF, runtime / PKG_NAME)

    def checked(binary, needed, status, *flags):
        out = work / binary
        receipt = out.with_suffix(".json")
        run([*build, "--receipt", receipt, *flags, "-o", out, source], work, settings)
        verified_artifact(receipt.read_bytes(), out, target, release=True)
        report = run([readelf, "-d", "-r", "-s", "-W", out], work, settings).stdout.decode()
        found = [row.split("[", 1)[1].split("]", 1)[0] for row in report.splitlines() if "(NEEDED)" in row]
        require(found == [needed, "libm.so.6", "libc.so.6"], report)
        require("JUMP_SLOT" in report and LIB in report and "RPATH" not in report and "RUNPATH" not in report, report)
        run([*prefix, out], work, launch, status=status)
        return out

    # Supply the runtime DSO even on glibc systems without the libutil compatibility package.
    util = "libutil.so.1"
    dso(clang, target, work, runtime / util, util, 73)
    for binary, flags in (("glibc", []), ("glibc-search", ["-L", empty])):
        checked(binary, util, 73, *flags, "-lutil", "-llibm.so", "-llibc.so")

    out = checked("cli", CLI_NAME, 73, "-L", short, "-L", wrong, "-L" + str(first), "-l" + LIB)
    no_loader_path = dict(settings, QEMU_LD_PREFIX=str(sysroot)) if prefix else settings
    missed = run([*prefix, out], work, no_loader_path, status=127)
    require(CLI_NAME.encode() in missed.stderr, missed.stderr)
    objdump = _objdump_cmd()
    if Path(objdump).name.startswith("llvm-objdump"):
        dump = run([objdump, "-d", "--section=.plt", out], work, settings).stdout
        require((b"jmp" if target == "x86_64-linux" else b"adrp") in dump, dump)

    def rejects(message, *flags):
        out = work / "invalid-output"
        receipt = out.with_suffix(".json")
        p = run([*build, "--receipt", receipt, *flags, "-o", out, source], work, settings, status=1)
        require(message in p.stderr and not out.exists() and not receipt.exists(), p.stderr)

    rejects(b"shared library not found", "-L", empty, "-l" + LIB)
    rejects(b"ELF machine", "-L", wrong, "-l" + LIB)
    rejects(b"ELF class or byte order", "-L", short, "-l" + LIB)
    script = work / "script"
    script.mkdir()
    (script / LEAF).write_text("INPUT ( libmissing.so )\n", encoding="utf-8")
    rejects(b"ELF64 shared library", "-L", script, "-l" + LIB)
    malformed = work / "malformed"
    malformed.mkdir()
    corrupt_soname(first / LEAF, malformed / LEAF)
    rejects(b"invalid ELF library name offset", "-L", malformed, "-l" + LIB)
    truncated = bytearray((first / LEAF).read_bytes())
    struct.pack_into("<Q", truncated, 32, len(truncated) - 1)
    (malformed / LEAF).write_bytes(truncated)
    rejects(b"invalid ELF program header table", "-L", malformed, "-l" + LIB)
    dso(clang, target, work, malformed / LEAF, "relative/path.so", 19)
    rejects(b"invalid ELF library name", "-L", malformed, "-l" + LIB)

    glibc = work / "glibc-wrappers"
    glibc.mkdir()
    wrapper = glibc / "libm.so"
    original = "/* GNU ld script\n*/\nOUTPUT_FORMAT(elf64)\nGROUP ( /lib/libm.so.6 AS_NEEDED ( other.so ) )\n"
    wrapper.write_text(original, encoding="utf-8")
    shutil.copyfile(first / LEAF, glibc / "libm.so.6")
    checked("glibc-alias", CLI_NAME, 73, "-L", glibc, "-lm")
    wrapper.write_text("/* GNU ld script */\nGROUP(libm.so.6)\n", encoding="utf-8")
    checked("short-glibc-alias", CLI_NAME, 73, "-L", glibc, "-llibm.so")
    boundary = original.encode().ljust(512)
    wrapper.write_bytes(boundary)
    checked("glibc-alias-at-limit", CLI_NAME, 73, "-L", glibc, "-lm")
    for contents in (boundary + b" ", original.encode() + b"INPUT ( other.so )\n",
                     boundary + b"INPUT ( other.so )\n"):
        wrapper.write_bytes(contents)
        rejects(b"ELF64 shared library", "-L", glibc, "-lm")
    wrapper.write_text(original[:original.index(" AS_NEEDED")], encoding="utf-8")
    rejects(b"ELF64 shared library", "-L", glibc, "-lm")
    wrapper.write_text(original.replace("/lib/libm.so.6", "/lib/override.so.6"), encoding="utf-8")
    rejects(b"ELF64 shared library", "-L", glibc, "-lm")
    shutil.copyfile(package / LEAF, wrapper)
    checked("direct-elf-before-alias", PKG_NAME, 92, "-L", glibc, "-lm")
    dso(clang, target, work, wrapper, "libm.so", 73)
    shutil.copyfile(wrapper, runtime / "libm.so")
    checked("explicit-soname", "libm.so", 73, "-L", glibc, "-llibm.so")

    # A runtime-only directory can supply a different SONAME. A later linker name still wins.
    sqlite = "libsqlite3.so.0"
    shutil.copyfile(first / LEAF, first / sqlite)
    shutil.copyfile(wrong / LEAF, wrong / sqlite)
    checked("runtime-only", CLI_NAME, 73, "-L", wrong, "-L", first, "-lsqlite3")
    shutil.copyfile(package / LEAF, package / "libsqlite3.so")
    checked("linker-name", PKG_NAME, 92, "-L", first, "-L", package, "-lsqlite3")
    (first / sqlite).write_bytes(b"")
    rejects(b"ELF64 shared library", "-L", first, "-lsqlite3")

    raw = work / "no-soname"
    raw_leaf = "libqq-elf-search-plain.so.7"
    dso(clang, target, work, raw / raw_leaf, None, 73)
    shutil.copyfile(raw / raw_leaf, runtime / raw_leaf)
    checked("literal", raw_leaf, 73, "-L", raw, "-l" + raw_leaf)
    checked("literal-loader", raw_leaf, 73, "-L", empty, "-l" + raw_leaf)
    for directory in (short, wrong):
        shutil.copyfile(directory / LEAF, directory / raw_leaf)
        shutil.copyfile(directory / LEAF, directory / "libm.so")
    checked("literal-other-abi", raw_leaf, 73, "-L", short, "-L", wrong, "-l" + raw_leaf)
    checked("known-other-abi", CLI_NAME, 73, "-L", short, "-L", wrong, "-L", first, "-l" + LIB, "-lm")

    dependency(qq, build, prefix, work, settings, launch, package / LEAF)
    manifest = work / "qq.toml"
    if not prefix:
        active = dict(launch, PATH=str(Path(clang).parent) + os.pathsep + os.defpath)
        compare = [qq, "test", "-t", target, "--verify-output", "--diff"]
        tested = run([*compare, "-L", raw, "-l" + raw_leaf, source], work, active)
        require(b"1 passed, 0 failed" in tested.stdout, tested.stdout)
        manifest.write_text(f'name = "elf-search"\n[link]\nlibs = ["{raw_leaf}"]\nsearch = ["no-soname"]\n',
                            encoding="utf-8")
        tested = run([*compare, source], work, active)
        require(b"1 passed, 0 failed" in tested.stdout, tested.stdout)

    manifest.write_text(f'name = "elf-search"\n[link]\nlibs = ["{LIB}"]\nsearch = ["package-libs"]\n',
                        encoding="utf-8")
    checked("manifest", PKG_NAME, 92)
    checked("precedence", CLI_NAME, 73, "-L", first)

    if prefix:
        tools = work / "tools"
        tools.mkdir()
        (tools / f"qemu-{target.split('-')[0]}").symlink_to(prefix[0])
        launch["PATH"] = str(tools)
    tested = run([qq, "test", "-t", target, "--verify-output", "-L", first, source], work, launch)
    require(b"1 passed, 0 failed" in tested.stdout, tested.stdout)
    run([qq, "run", "-t", target, "-L", first, source], work, launch, status=73)
    print(f"PASS {target} explicit DSO search, manifest precedence, loader names and bad inputs")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--target", choices=TARGETS, action="append")
    parser.add_argument("--aarch64-sysroot", type=Path)
    args = parser.parse_args()
    clang = shutil.which("clang")
    readelf = shutil.which("readelf")
    if sys.platform != "linux" or not clang or not shutil.which("ld.lld") or not readelf:
        print("SKIP explicit ELF search needs Linux, readelf, Clang and LLD for the fixtures")
        return
    with tempfile.TemporaryDirectory(prefix="qq-elf-search-") as directory:
        for target in dict.fromkeys(args.target or TARGETS):
            exercise(args.qq.resolve(), clang, readelf, target, Path(directory).resolve() / target,
                     args.aarch64_sysroot if target == "aarch64-linux" else None)


if __name__ == "__main__":
    main()
