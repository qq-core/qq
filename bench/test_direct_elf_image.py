#!/usr/bin/env python3
"""Link, verify and run x86-64, AArch64 and RV64 ELF images with C imports."""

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
LOADERS = {
    "x86_64-linux": "/lib64/ld-linux-x86-64.so.2",
    "aarch64-linux": "/lib/ld-linux-aarch64.so.1",
    "riscv64-linux": "/lib/ld-linux-riscv64-lp64d.so.1",
}
TARGETS = tuple(LOADERS)


def _run(args, settings):
    result = subprocess.run(args, env=settings, capture_output=True, timeout=60)
    assert result.returncode == 0, (args, result.returncode, result.stdout, result.stderr)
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


def _section_offset(data, section):
    sh, = struct.unpack_from("<Q", data, 40)
    step, count, names = struct.unpack_from("<HHH", data, 58)
    strings, = struct.unpack_from("<Q", data, sh + names * step + 24)
    for slot in range(sh, sh + step * count, step):
        name = strings + struct.unpack_from("<I", data, slot)[0]
        if data[name:data.index(0, name)] == section:
            return struct.unpack_from("<Q", data, slot + 24)[0]
    raise AssertionError(f"Missing section {section!r}")


def _inspect(exe, target, settings, environment=False):
    if readelf := shutil.which("readelf"):
        report = _run([readelf, "-W", "-l", "-d", "-r", "-s", "-S", exe], settings).decode()
        for name in ("GNU_RELRO", "BIND_NOW", ".dynsym", ".dynstr", ".hash", ".rela.plt", ".got.plt"):
            assert name in report, (target, name, report)
        needed = [row.split("[", 1)[1].split("]", 1)[0] for row in report.splitlines() if "(NEEDED)" in row]
        assert sorted(needed) == ["libc.so.6", "libm.so.6", "libsqlite3.so.0"], (target, needed)
        symbols = {row.split()[4] for row in report.splitlines() if "JUMP_SLOT" in row}
        assert {"abs", "cos", "sqlite3_libversion_number"} <= symbols, (target, symbols)
        bindings = [row.split()[4] for row in report.splitlines() if "GLOB_DAT" in row]
        assert bindings == (["__environ"] if environment else []), (target, bindings)
    tool = _objdump_cmd()
    if Path(tool).name.startswith("llvm-objdump"):
        dump = _run([tool, "-d", "--section=.plt", exe], settings)
        mnemonic = {"x86_64-linux": b"jmp", "aarch64-linux": b"adrp", "riscv64-linux": b"auipc"}
        assert mnemonic[target] in dump, (target, dump)


def _exercise(generator, target, args, work, settings):
    exe = work / target
    _run([generator, target, exe], settings)
    exe.chmod(0o700)
    _inspect(exe, target, settings)
    data = exe.read_bytes()
    malformed = work / f"{target}-invalid"

    def reject(offset, mask, reason, image=data):
        changed = bytearray(image)
        changed[offset] ^= mask
        malformed.write_bytes(changed)
        result = subprocess.run([generator, target, malformed, "verify"], env=settings, capture_output=True, timeout=20)
        assert result.returncode == 1 and reason in result.stderr, (target, offset, result)

    slot = _section_offset(data, b".rela.plt")
    reject(slot, 8, b"jump slot relocation")
    with_env = None
    if target == "riscv64-linux":
        assert struct.unpack_from("<I", data, 48)[0] == 4  # EF_RISCV_FLOAT_ABI_DOUBLE
        assert struct.unpack_from("<I", data, slot + 8)[0] == 5  # R_RISCV_JUMP_SLOT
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
