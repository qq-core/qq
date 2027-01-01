#!/usr/bin/env python3
"""Boot freestanding qq via C11 and Clang/LLD on QEMU MPS2-AN386.

Thumb checks cover the ELF image, reset vectors and live UART. Only the RV32
control uses qq --verify-output. Both boards run the same qq application.
Put clang, ld.lld, qemu-system-arm and qemu-system-riscv32 on PATH.
"""

import argparse
import hashlib
import json
from pathlib import Path
import select
import struct
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BUILD = ("build", "--release", "--freestanding", "--stack-limit", "4096")

# CRC-16/MODBUS of one byte supplied by the host after the UART is ready.
APP = r"""import board

main() word uses mem mmio:
 board.init()
 board.put('?')
 v=board.get() as word
 crc word=0xffff
 for _..8:
  mix=(crc^v)&1
  crc>>=1
  if mix!=0: crc^=0xa001
  v>>=1
 for _..4:
  d=(crc>>12)&15
  crc<<=4
  board.put((if d<10: d+48 else: d+87) as byte)
 board.put('\n')
 board.done()
 0
"""

# CMSDK APB UART0. A SYSRESETREQ ends QEMU with -no-reboot.
MPS2 = (ROOT / "bench" / "fixtures" / "board.qq").read_text()

# NS16550A UART0 and the virt test finisher.
VIRT = """\
const UART=0x10000000
init() uses mem mmio: store((UART+3) as *byte,3)
put(b byte) uses mem mmio:
 while (load((UART+5) as const *byte)&0x20)==0 {}
 store(UART as *byte,b)
get() byte uses mem mmio:
 while (load((UART+5) as const *byte)&1)==0 {}
 load(UART as const *byte)
done() uses mem mmio:
 while (load((UART+5) as const *byte)&0x40)==0 {}
 store(0x100000 as *word,0x5555)
"""

START = """\
.syntax unified
.cpu cortex-m4
.thumb
.section .vectors, "a", %progbits
.word 0x20010000
.word reset
.rept 14
.word fault
.endr
.section .text.reset, "ax", %progbits
.global reset
.thumb_func
reset:
 movs r0,#0
 movs r1,#0
 bl main
.thumb_func
fault:
 wfi
 b fault
"""

# No CRT, copy-down or zero-fill code. Refuse images needing static RAM.
# The C entry writes its argument globals before use. The raw boot has no CRT
# to copy initialized data or prepare other static state.
BSS_LIMIT = 8
LAYOUT = f"""\
ENTRY(reset)
PHDRS {{ image PT_LOAD FLAGS(5); }}
SECTIONS {{
 .vectors 0 : {{ KEEP(*(.vectors)) }} :image
 .text : {{ *(.text*) *(.rodata*) }} :image
 .data : {{ *(.data*) }} :image
 .bss (NOLOAD) : {{ *(.bss*) *(COMMON) }} :image
 ASSERT(SIZEOF(.data)==0, "initialized data is unsupported by this boot harness")
 ASSERT(SIZEOF(.bss)<={BSS_LIMIT}, "unexpected static zero-fill in this boot harness")
 /DISCARD/ : {{ *(.ARM.exidx*) *(.ARM.extab*) *(.comment*) }}
}}
"""


def run(cwd: Path, *command, reject=None):
    result = subprocess.run(command, cwd=cwd, text=True, capture_output=True, timeout=30)
    if reject:
        if result.returncode != 1 or reject not in result.stderr:
            raise AssertionError(f"expected {reject}: {result}")
    elif result.returncode:
        raise RuntimeError(f"{command} failed\n{result.stdout}{result.stderr}")


def thumb_image(elf: bytes) -> tuple[int, bytes]:
    """Extract the single read-only, executable load segment at address zero."""
    if len(elf) < 84 or elf[:7] != b"\x7fELF\x01\x01\x01":
        raise ValueError("expected little-endian ELF32")
    kind, arch, version, entry, ph, _, flags, ehsize, entsize, count = struct.unpack_from("<HHIIIIIHHH", elf, 16)
    if (kind, arch, version, flags >> 24) != (2, 40, 1, 5):
        raise ValueError("expected an Arm EABI5 executable")
    if (ehsize, entsize, count) != (52, 32, 1) or not 52 <= ph <= len(elf) - 32:
        raise ValueError("unexpected program header table")
    tag, offset, vaddr, paddr, size, mem, perm, _ = struct.unpack_from("<8I", elf, ph)
    if (tag, vaddr, paddr, perm) != (1, 0, 0, 5) or not 66 <= size <= 4 << 20:
        raise ValueError("unexpected MPS2 load segment")
    if not 0 <= mem - size <= BSS_LIMIT:
        raise ValueError("unexpected MPS2 zero-fill extent")
    if offset < ph + 32 or offset + size > len(elf):
        raise ValueError("truncated or overlapping segment")
    image = elf[offset:offset + size]
    sp, *handlers = struct.unpack_from("<16I", image)
    if sp != 0x20010000 or handlers[0] != entry:
        raise ValueError("incorrect initial stack or reset vector")
    if any(h % 2 == 0 or not 64 <= h - 1 <= size - 2 for h in handlers):
        raise ValueError("exception vector outside Thumb code")
    return offset, image


def boot_command(machine: list[str], kernel: str) -> list[str]:
    return [*machine, "-display", "none", "-monitor", "none", "-serial", "stdio", "-no-reboot", "-kernel", kernel]


def check_shift_results(work, machine, release):
    cmd = [*boot_command(machine, "image.bin"), "-device", "loader,file=shift-input.bin,addr=0x20001000,force-raw=on"]
    mask = (1 << 64) - 1
    for value in (0x8123456789abcdef, 0x7123456789abcdef):
        signed = value if value < (1 << 63) else value - (1 << 64)
        for count in (0, 1, 31, 32, 33, 63, 64, 97, (1 << 32) + 32):
            (work / "shift-input.bin").write_bytes(struct.pack("<QQ", value, count))
            n = count & 63
            expected = struct.pack("<QQq", (value << n) & mask, value >> n, signed >> n)
            p = subprocess.run(cmd, cwd=work, input=b"", capture_output=True, check=True, timeout=10)
            if p.stdout != expected:
                raise AssertionError((value, count, p.stdout.hex(), expected.hex()))
    print(f"PASS Cortex-M4 {'release' if release else 'debug'} variable 64-bit shifts and masked counts")


def boot(cwd: Path, machine: list[str], kernel: str):
    command = boot_command(machine, kernel)
    for request, expected in ((b"X", b"babe\n"), (b"\xa5", b"3b7f\n")):
        with subprocess.Popen(command, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, bufsize=0) as proc:
            try:
                if not select.select([proc.stdout], [], [], 5)[0] or proc.stdout.read(1) != b"?":
                    raise AssertionError(f"{machine} did not issue the UART prompt")
                reply, errors = proc.communicate(request, timeout=5)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()
        if proc.returncode != 0 or reply != expected:
            raise AssertionError(f"{machine} input {request!r} returned {proc.returncode}: {reply!r} {errors!r}")


def application(tmp: Path, board: str):
    tmp.mkdir()
    (tmp / "main.qq").write_text(APP)
    (tmp / "board.qq").write_text(board)


def build_thumb(tmp: Path, compiler: Path, flags=BUILD, *, start=START):
    (tmp / "start.S").write_text(start)
    (tmp / "layout.ld").write_text(LAYOUT)
    run(tmp, compiler, *flags, "-t", "c11", "main.qq", "-o", "app.c")
    run(tmp, "clang", "--target=thumbv7em-none-eabi", "-mcpu=cortex-m4", "-mthumb", "-mfloat-abi=soft",
        "-Oz", "-ffreestanding", "-nostdinc", "-nostdlib", "-fuse-ld=lld",
        "-Wl,--no-undefined,--gc-sections,-T,layout.ld", "start.S", "app.c", "-o", "image.elf")
    elf = (tmp / "image.elf").read_bytes()
    offset, image = thumb_image(elf)
    for index in (18, offset, offset + 4, offset + 8):
        damaged = bytearray(elf)
        damaged[index] ^= 1
        try:
            thumb_image(damaged)
        except ValueError:
            continue
        raise AssertionError(f"accepted incorrect machine or vector at byte {index}")
    memsz = struct.unpack_from("<I", elf, 28)[0] + 20
    for invalid in (len(image) - 1, len(image) + BSS_LIMIT + 1):
        damaged = bytearray(elf)
        struct.pack_into("<I", damaged, memsz, invalid)
        try:
            thumb_image(damaged)
        except ValueError as error:
            if str(error) == "unexpected MPS2 zero-fill extent":
                continue
            raise
        raise AssertionError("accepted an invalid MPS2 zero-fill extent")
    (tmp / "image.bin").write_bytes(image)
    return len(image)


def thumb(tmp: Path, compiler: Path):
    application(tmp, MPS2)
    (tmp / "heap.qq").write_text("main() uses alloc mem: _=alloc(1)\n")
    run(tmp, compiler, "check", "--no-cache", "--freestanding", "heap.qq", reject="E135")
    run(tmp, compiler, "check", "--no-cache", "--freestanding", "--stack-limit", "1", "main.qq", reject="E136")
    size = build_thumb(tmp, compiler)
    boot(tmp, ["qemu-system-arm", "-M", "mps2-an386"], "image.bin")
    print(f"PASS {compiler.name} C11 to Thumbv7E-M, {size} bytes, ELF, vectors and UART")


def build_raw(tmp: Path, compiler: Path, target: str, flags=BUILD):
    run(tmp, compiler, *flags, "-t", target, "--verify-output", "--receipt", "receipt.json",
        "main.qq", "-o", "raw.bin")
    raw = (tmp / "raw.bin").read_bytes()
    report = json.loads((tmp / "receipt.json").read_text())
    if (report["target"] != target or report["backend_verified"] is not True
            or report["release"] is not ("--release" in flags) or report["verified_instructions"] <= 0
            or report["reachable_extern_count"] != 0 or report["verified_syscalls"] != 0
            or report["artifact_bytes"] != len(raw)
            or report["artifact_sha256"] != hashlib.sha256(raw).hexdigest()):
        raise AssertionError(report)
    return raw


def rv32(tmp: Path, compiler: Path):
    application(tmp, VIRT)
    raw = build_raw(tmp, compiler, "riscv32-raw")
    boot(tmp, ["qemu-system-riscv32", "-M", "virt", "-bios", "none"], "raw.bin")
    print(f"PASS riscv32-raw control, {len(raw)} bytes, --verify-output and UART")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, help="also boot the Stage 0 C11 output")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-thumb-") as directory:
        tmp = Path(directory)
        thumb(tmp / "selfhost", args.qq.resolve())
        if args.qqc:
            thumb(tmp / "stage0", args.qqc.resolve())
        rv32(tmp / "rv32", args.qq.resolve())
