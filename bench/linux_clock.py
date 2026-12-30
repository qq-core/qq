"""Shared Linux poll clocks for compiler and program subprocesses."""

import subprocess


def _static_elf(binary):
    # LD_PRELOAD needs a program interpreter. Keep unknown formats on the strict path.
    with binary.open("rb") as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:7] != b"\x7fELF\x02\x01\x01":
            return False
        size = int.from_bytes(header[54:56], "little")
        count = int.from_bytes(header[56:58], "little")
        if size != 56 or count in (0, 0xffff):
            return False
        offset = int.from_bytes(header[32:40], "little")
        if offset < len(header) or offset + size * count > binary.stat().st_size:
            return False
        stream.seek(offset)
        table = stream.read(size * count)
    kinds = {int.from_bytes(table[i:i + 4], "little") for i in range(0, len(table), size)}
    return len(table) == size * count and 1 in kinds and 3 not in kinds  # PT_LOAD without PT_INTERP


def poll_clock(binary, library):
    """Return loader settings for a process launched in the library directory."""
    if _static_elf(binary):
        print(f"{binary.name} uses real poll deadlines without LD_PRELOAD")
        return {}
    # The loader splits absolute paths containing spaces or colons.
    return {"LD_PRELOAD": f"./{library.name}"}


def build_clock(source, library, *, cc, timeout):
    build = subprocess.run(
        [cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC", source, "-o", library, "-ldl"],
        capture_output=True, timeout=timeout,
    )
    if build.returncode or build.stderr:
        raise AssertionError(build)
