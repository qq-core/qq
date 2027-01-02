"""Select QEMU's Linux library prefix from each verified ELF image."""
import os
import struct
import sys


def interpreter(image):
    with open(image, "rb") as f:
        header = f.read(64)
        if len(header) != 64 or header[:6] != b"\x7fELF\x02\x01":
            raise ValueError("expected a little-endian ELF64 image")
        offset, = struct.unpack_from("<Q", header, 32)
        size, count = struct.unpack_from("<HH", header, 54)
        length = os.fstat(f.fileno()).st_size
        if size < 56 or offset + size * count > length:
            raise ValueError("invalid ELF program header table")
        for i in range(count):
            f.seek(offset + size * i)
            if f.read(4) == b"\x03\0\0\0":  # PT_INTERP
                start, n = struct.unpack("<4xQ16xQ", f.read(36))
                if not 2 <= n <= 4096 or start + n > length:
                    raise ValueError("invalid ELF interpreter size")
                f.seek(start)
                path = f.read(n)
                if path[-1:] != b"\0" or b"\0" in path[:-1]:
                    raise ValueError("invalid ELF interpreter")
                return path[:-1]
        return None


if __name__ == "__main__":
    emulator, root, probe, image, *args = sys.argv[1:]
    # -L also redirects open("/") into the sysroot. Static binaries using
    # descriptor-relative paths must see the same root as the test harness.
    loader = interpreter(image)
    flags = ["-L", root] if root and loader else []
    # Keep evidence outside guest output. A static program can print the same
    # line and return the same status as QEMU.
    if probe:
        if loader:
            with open(probe, "wb") as record:
                record.write(loader)
        elif os.path.exists(probe):
            os.unlink(probe)
    os.environ.pop("QEMU_LD_PREFIX", None)
    os.execv(emulator, [emulator, *flags, image, *args])


from contextlib import contextmanager
from pathlib import Path
import shlex
import tempfile

if __package__:
    from bench.direct_host import LOADERS, QemuRunner
else:
    from direct_host import LOADERS, QemuRunner


def sysroots(targets, options):
    roots = {}
    for item in options:
        target, sep, value = item.partition("=")
        if not (sep and value and target.endswith("-linux") and targets.get(target)):
            raise ValueError(f"expected a selected QEMU target and sysroot (TARGET=DIR), got {item!r}")
        if target in roots or not Path(value).is_dir():
            raise ValueError(f"duplicate or missing QEMU sysroot {item!r}")
        roots[target] = str(Path(value).resolve())
    for target, runner in targets.items():
        if not runner or not target.endswith("-linux") or target in roots:
            continue
        configured = os.environ.get("QEMU_LD_PREFIX")
        prefix = Path(configured or f"/usr/{target}-gnu")
        if configured or any(prefix.glob("lib*/ld-linux-*.so.*")):
            roots[target] = str(prefix.resolve())
    return roots


@contextmanager
def drivers(targets, roots):
    emulated = {t: r for t, r in targets.items() if t in LOADERS and r}
    if not emulated:
        yield targets, None
        return
    # qq test finds its runner on PATH. Route it and standalone programs
    # through the same wrapper and keep the real command in the report.
    with tempfile.TemporaryDirectory(prefix="qq-qemu-") as folder:
        runners = dict(targets)
        for target, (tool,) in emulated.items():
            root = roots.get(target, "")
            wrapper = Path(folder) / ("qemu-" + target.split("-")[0])
            runner = QemuRunner(str(wrapper))
            loader = Path(LOADERS[target])
            available = loader.is_file() or (root and (Path(root) / loader.relative_to("/")).is_file())
            probe = "" if available else str(runner.missing)
            argv = [sys.executable, "-IS", str(Path(__file__).resolve()), str(Path(tool).absolute()), root, probe]
            wrapper.write_text('#!/bin/sh\nexec ' + shlex.join(argv) + ' "$@"\n', encoding="utf-8")
            wrapper.chmod(0o700)
            runners[target] = runner
        yield runners, folder
