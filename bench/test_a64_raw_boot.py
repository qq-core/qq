#!/usr/bin/env python3
"""Verify flat AArch64 images and boot the freestanding PL011 example on QEMU."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import selectors
import shutil
import struct
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
TARGET = "aarch64-raw"
EXPECTED = b"qq-os: hello PL011\r\n"


def boot(emulator, image):
    # QEMU enters the raw image without a usable stack. Keep the compiled bytes intact.
    boot_image = image.with_suffix(".boot")
    start = struct.pack("<4I", 0xd2a80200, 0x9100001f, 0xd503201f, 0xd503201f)
    boot_image.write_bytes(start + image.read_bytes())
    command = [emulator, "-M", "virt", "-cpu", "cortex-a53", "-display", "none", "-monitor", "none",
               "-serial", "stdio", "-nic", "none", "-kernel", boot_image]
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        try:
            data = bytearray()
            end = time.monotonic() + 10
            with selectors.DefaultSelector() as uart:
                uart.register(proc.stdout, selectors.EVENT_READ)
                while len(data) < len(EXPECTED) and uart.select(max(0, end - time.monotonic())):
                    block = os.read(proc.stdout.fileno(), 256)
                    if not block:
                        break
                    data.extend(block)
                    if not EXPECTED.startswith(data):
                        break
            if not (data == EXPECTED):
                raise AssertionError((bytes(data), EXPECTED))
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()


def check(qq, work, emulator):
    source = ROOT / "examples" / "kernel_a64.qq"
    image, receipt = work / "kernel.bin", work / "kernel.json"
    build = [qq, "build", "--freestanding", "-t", TARGET, "-o", image]
    verify = ["--verify-output", "--receipt", receipt]
    for profile in ([], ["--release"]):
        cmd = [*build, "--stack-limit", "4096", *profile, source]
        subprocess.run(cmd, check=True, timeout=30)
        plain = image.read_bytes()
        image.unlink()
        subprocess.run([*cmd, *verify], check=True, timeout=30)
        if not (image.read_bytes() == plain):
            raise AssertionError()
        report = json.loads(receipt.read_text())
        if not (report["target"] == TARGET and report["release"] == bool(profile) and report["backend_verified"]):
            raise AssertionError()
        if not (report["artifact_bytes"] == len(plain)):
            raise AssertionError()
        if not (report["artifact_sha256"] == hashlib.sha256(plain).hexdigest()):
            raise AssertionError()
        if not (report["verified_functions"] > 1 and 0 < report["verified_instructions"] * 4 < len(plain)):
            raise AssertionError()
        if not (report["verified_syscalls"] == report["reachable_extern_count"] == 0):
            raise AssertionError()
        if emulator:
            boot(emulator, image)

    previous = image.read_bytes(), receipt.read_bytes()
    invalid = work / "invalid.qq"
    opcode = work / "opcode.bin"
    for profile in ([], ["--release"]):
        bad_opcode = "main() uses mmio: asm_u32(0xffffffff)\n"
        invalid.write_text(bad_opcode)
        subprocess.run([*build[:-1], opcode, *profile, invalid], check=True, timeout=30)
        offset = opcode.read_bytes().index(b"\xff" * 4)
        for program, error in (
            (bad_opcode, f"at offset 0x{offset:x}\n"),
            ("main() uses io: exit(1)\n", "error[E135]"),
        ):
            invalid.write_text(program)
            result = subprocess.run([*build, *verify, *profile, invalid], capture_output=True, text=True, timeout=30)
            if not (result.returncode == 1 and error in result.stderr):
                raise AssertionError(result)
            if not (previous == (image.read_bytes(), receipt.read_bytes())):
                raise AssertionError()
        small_cmd = [*build, *verify, *profile, "--stack-limit", "1", source]
        small = subprocess.run(small_cmd, capture_output=True, timeout=30)
        if not (small.returncode == 1 and b"error[E136]" in small.stderr):
            raise AssertionError(small)
        if not (previous == (image.read_bytes(), receipt.read_bytes())):
            raise AssertionError()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    emulator = shutil.which("qemu-system-aarch64")
    if not emulator:
        if args.require_emu:
            parser.error("qemu-system-aarch64 is required")
        print("SKIP AArch64 QEMU boot, qemu-system-aarch64 unavailable")
    os.environ["QQ_STD"] = str(ROOT / "std")
    with tempfile.TemporaryDirectory(prefix="qq-a64-raw-") as work:
        check(args.qq.resolve(), Path(work), emulator)
    if emulator:
        print("PASS QEMU Cortex-A53 PL011 UART in default and release builds")
    print("PASS AArch64 raw receipts and rejected opcode, host I/O and stack below the required limit")


if __name__ == "__main__":
    main()
