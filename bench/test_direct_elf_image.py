#!/usr/bin/env python3
"""Link, verify and run x86-64 and AArch64 ELF images with C imports."""

import argparse
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

from direct_host import direct_runner
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("x86_64-linux", "aarch64-linux")


def _run(args, settings):
    result = subprocess.run(args, env=settings, capture_output=True, timeout=60)
    assert result.returncode == 0, (args, result.returncode, result.stdout, result.stderr)
    return result.stdout


def dynamic_runner(target, root, sysroot=None, libdir=None):
    prefix = direct_runner(target, root)
    if prefix == ():
        if target == TARGETS[0]:
            return prefix if Path("/lib64/ld-linux-x86-64.so.2").is_file() else None
        return prefix if Path("/lib/ld-linux-aarch64.so.1").is_file() else None
    if prefix is None or target != TARGETS[1]:
        return None
    sysroot = (sysroot or Path("/usr/aarch64-linux-gnu")).resolve()
    dirs = (libdir.resolve(),) if libdir else (
        sysroot / "lib", sysroot / "lib/aarch64-linux-gnu", sysroot / "usr/lib/aarch64-linux-gnu",
        Path("/usr/lib/aarch64-linux-gnu"),
    )
    library = next((path for path in dirs if (path / "libsqlite3.so.0").is_file()), None)
    if (sysroot / "lib/ld-linux-aarch64.so.1").is_file() and library is not None:
        return (*prefix, "-L", str(sysroot), "-E", f"LD_LIBRARY_PATH={library}")
    if libdir:
        raise AssertionError(f"AArch64 loader or SQLite is missing in {sysroot} and {dirs}")
    return None


def _section_offset(data, section):
    sh, = struct.unpack_from("<Q", data, 40)
    step, count, names = struct.unpack_from("<HHH", data, 58)
    strings, = struct.unpack_from("<Q", data, sh + names * step + 24)
    for slot in range(sh, sh + step * count, step):
        name = strings + struct.unpack_from("<I", data, slot)[0]
        if data[name:data.index(0, name)] == section:
            return struct.unpack_from("<Q", data, slot + 24)[0]
    raise AssertionError(f"Missing section {section!r}")


def _inspect(exe, target, settings):
    if readelf := shutil.which("readelf"):
        report = _run([readelf, "-W", "-l", "-d", "-r", "-s", "-S", exe], settings).decode()
        for name in ("GNU_RELRO", "BIND_NOW", ".dynsym", ".dynstr", ".hash", ".rela.plt", ".got.plt"):
            assert name in report, (target, name, report)
        needed = [row.split("[", 1)[1].split("]", 1)[0] for row in report.splitlines() if "(NEEDED)" in row]
        assert sorted(needed) == ["libc.so.6", "libm.so.6", "libsqlite3.so.0"], (target, needed)
        symbols = {row.split()[4] for row in report.splitlines() if "JUMP_SLOT" in row}
        assert {"abs", "cos", "sqlite3_libversion_number"} <= symbols, (target, symbols)
    tool = _objdump_cmd()
    if Path(tool).name.startswith("llvm-objdump"):
        dump = _run([tool, "-d", "--section=.plt", exe], settings)
        assert (b"jmp" if target == TARGETS[0] else b"adrp") in dump, (target, dump)


def _exercise(generator, target, args, work, settings):
    exe = work / target
    _run([generator, target, exe], settings)
    exe.chmod(0o700)
    _inspect(exe, target, settings)
    data = bytearray(exe.read_bytes())
    slot = _section_offset(data, b".rela.plt")
    data[slot] ^= 8
    malformed = work / f"{target}-bad-relocation"
    malformed.write_bytes(data)
    result = subprocess.run([generator, target, malformed, "verify"], env=settings, capture_output=True, timeout=20)
    assert result.returncode == 1 and b"jump slot relocation" in result.stderr, (target, result)
    runner = dynamic_runner(target, ROOT, args.aarch64_sysroot, args.aarch64_libs)
    if runner is None:
        print(f"PASS {target} ELF inspection and verifier rejection, SKIP execution without a hosted runner")
        return
    _run([*runner, exe], settings)
    print(f"PASS {target} ELF inspection, verifier rejection, and live libc, libm and SQLite calls")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--aarch64-sysroot", type=Path)
    parser.add_argument("--aarch64-libs", type=Path)
    args = parser.parse_args()
    host = next((target for target in TARGETS if direct_runner(target, ROOT) == ()), None)
    if sys.platform != "linux" or host is None:
        print("SKIP direct ELF image test requires a supported Linux host")
        return
    with tempfile.TemporaryDirectory(prefix="qq-elf-image-") as temp:
        work = Path(temp)
        package = work / "selfhost"
        shutil.copytree(ROOT / "selfhost", package, symlinks=True)
        fixture = shutil.copy2(
            ROOT / "bench/fixtures/direct_elf_image.qq.in", package / "src/direct_elf_image.qq"
        )
        empty = work / "empty"
        empty.mkdir()
        settings = {"PATH": str(empty), "QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1", "LC_ALL": "C"}
        generator = work / "emit-elf"
        flags = ("build", "--release", "-t", host, "--verify-output")
        _run([args.qq.resolve(), *flags, "-o", generator, fixture], settings)
        for target in TARGETS:
            _exercise(generator, target, args, work, settings)


if __name__ == "__main__":
    main()
