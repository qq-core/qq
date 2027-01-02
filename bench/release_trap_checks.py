"""Process, receipt and ELF checks shared by the release trap tests."""

import struct
import subprocess

from direct_host import verified_artifact


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def run(*args, check=True, cwd=None, timeout=45):
    return subprocess.run(args, check=check, cwd=cwd, timeout=timeout, capture_output=True)


def build_release(qq, target, out, *inputs, cwd=None):
    cmd = [qq, "build", "--release", "-t", target, "-o", out, *inputs]
    out.unlink(missing_ok=True)
    if target == "c11":
        run(*cmd, cwd=cwd)
    else:
        built = run(*cmd, "--verify-output", "--receipt", "-", cwd=cwd)
        verified_artifact(built.stdout, out, target, release=True)
    return out.read_bytes()


def expect(result, output=b"", *, trap=None):
    expected = (0, output, b"") if trap is None else (1, b"", trap)
    require((result.returncode, result.stdout, result.stderr) == expected, (expected, result))


def direct_rodata(data):
    phoff, shoff = struct.unpack_from("<QQ", data, 32)
    phsize, phnum, shsize, shnum, shnames = struct.unpack_from("<HHHHH", data, 54)
    sections = [struct.unpack_from("<IIQQQQ", data, shoff + i * shsize) for i in range(shnum)]
    strings = sections[shnames][4]
    section = next((s for s in sections if data.startswith(b".rodata\0", strings + s[0])), None)
    require(section is not None, "missing .rodata")
    _, _, flags, address, start, size = section
    require(flags & 3 == 2, ".rodata must be allocated and nonwritable")

    mapped = False
    for i in range(phnum):
        kind, flags, offset, va, _, filesz, memsz, align = struct.unpack_from("<IIQQQQQQ", data, phoff + i * phsize)
        if kind != 1:
            continue
        if flags & 2 and memsz:
            # Check whole pages at the direct writer's advertised page alignment.
            align = max(align, 1)
            low = va // align * align
            high = (va + memsz + align - 1) // align * align
            require(address + size <= low or high <= address, "writable load overlaps .rodata")
        if flags & 6 == 4 and 0 <= start - offset == address - va <= filesz - size:
            mapped = True
    require(mapped, ".rodata must be file-backed in a read-only load")
    return data[start:start + size]


def check_direct_layout(data, stripped, failures):
    sites = {}
    for code, reason, location in failures:
        file, _, line = location.rpartition(":")
        prefix = f"qq trap 0x{code:02x} ({reason}) at {file}:".encode()
        sites.setdefault(prefix, set()).add((line + "\n").encode())
    if stripped:
        require(all(prefix not in data for prefix in sites), "stripped ELF retains a trap header")
        return

    ro = direct_rodata(data)
    for prefix, lines in sites.items():
        header = ro.find(prefix) - 4
        require(header >= 0, ("missing trap header", prefix))
        require(ro.count(prefix) == 1, ("repeated trap header", prefix))
        require(header % 4 == 0 and struct.unpack_from("<I", ro, header)[0] == len(prefix), ("invalid header", prefix))
        after_header = (header + 4 + len(prefix) + 3) & ~3
        for line in lines:
            record = struct.pack("<IB", header, len(line)) + line
            found = any(ro.startswith(record, off) for off in range(after_header, len(ro), 4))
            require(found, ("missing trap record", prefix, line))
