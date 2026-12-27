"""Select an executable runner for direct native compiler targets."""
from __future__ import annotations

import os
from pathlib import Path
import platform
import shutil


def direct_runner(target: str, root: Path, *, test_driver: bool = False) -> tuple[str, ...] | None:
    """Return an optional command prefix, with an empty tuple for native runs."""
    system = platform.system()
    machine = platform.machine().lower()
    x64 = machine in ("x86_64", "amd64")
    arm64 = machine in ("aarch64", "arm64")
    if target == "x86_64-windows":
        return () if system == "Windows" and x64 else None
    if target in ("aarch64", "a64"):
        return () if system == "Darwin" and arm64 else None
    if target in ("x86_64-linux", "x64-linux"):
        if system == "Linux" and x64:
            return ()
        if system == "Linux":
            runner = shutil.which("qemu-x86_64") or shutil.which("qemu-x86_64-static")
            if runner:
                return (runner,)
        if test_driver:
            return None  # The compiler's Linux runner searches for QEMU only.
        blink = root / ".local" / "emu" / "bin" / "blink"
        return (str(blink),) if blink.is_file() and os.access(blink, os.X_OK) else None
    if system == "Linux" and target in ("aarch64-linux", "a64-linux", "riscv64-linux"):
        arch = "riscv64" if target == "riscv64-linux" else "aarch64"
        if machine == arch or (arch == "aarch64" and arm64):
            return ()
        runner = shutil.which(f"qemu-{arch}") or shutil.which(f"qemu-{arch}-static")
        if runner:
            return (runner,)
    return None
