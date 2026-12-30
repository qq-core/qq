#!/usr/bin/env python3
"""Verify flat AArch64 images, UART and freestanding traps on QEMU."""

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

from direct_host import unique_fields

ROOT = Path(__file__).resolve().parents[1]
TARGET = "aarch64-raw"
EXPECTED = b"qq-os: hello PL011\r\n"

INPUT = 0x40401000
RAM_CHECKS = f"""const INPUT={INPUT:#x}

main() uint uses mem:
 n=load(INPUT as const *uint)
 if load((INPUT+8) as const *word)==0:
  values uint[3]=[0x1122_3344_5566_7788,0x1020_3040_5060_7080,0x8899_aabb_ccdd_eeff]
  return values[n]
 0xffff_ffff_ffff_fff0/n
"""

CHECKED_INIT = """import std/math

_add_one(n uint) uint!overflow:
 if value=math.checked_add_u64(n,1): return value
 fail overflow

mut value uint=_add_one({value})?

main() uint uses state: value
"""

ALLOCATOR_GRANTS = f"""import std/alloc

struct Grant: data bytes,denied bool

Grant.try_alloc(size,align uint) ?bytes:
 if align!=1||denied: return none
 data

_fill(g *Grant,n uint) byte:
 b=alloc.buffer(g,n) !oom: return 'S'
 if b.data.len!=n||b.len!=0: return 'b'
 if n!=0: b.try_extend("qq") !oom: return 'e'
 b.try_push('!') !oom:
  if b.len==n&&(n==0||b.slice()=="qq"): return '+'
 'f'

main() uint uses mem:
 n=load({INPUT:#x} as const *uint)
 zero=load(({INPUT:#x}+8) as const *word)!=0
 if n>3: return '?'
 storage byte[3]=['a','b','c']
 g=Grant{{data=storage[..n] denied=zero&&n==1}}
 result=_fill(&g,if zero: 0 else: 2)
 if zero||n==1:
  if storage[..]!="abc": return 'w'
 elif storage[..]!="qqc": return 'w'
 result as uint
"""

# Report a normal return or an EL1 breakpoint from the verified payload over PL011.
TRAP_SHIM = """\
.text
.global _start
_start:
 mov x0,#0x40100000
 mov sp,x0
 mov x0,#0x300000
 msr cpacr_el1,x0
 adr x9,vectors
 msr vbar_el1,x9
 isb
 bl payload
 mov w1,#'R'
 b report
.balign 2048
vectors:
.rept 16
 b exception
 .space 124
.endr
exception:
 mov w1,#'X'
 mrs x2,esr_el1
 mov x3,#0xf2000000
 cmp x2,x3
 b.ne report
 mrs x2,elr_el1
 adr x3,payload
 cmp x2,x3
 b.lo report
 adr x3,payload_end
 cmp x2,x3
 b.hs report
 mov w1,#'T'
report:
 mov x8,#0x09000000
 mov w3,#0x301
 str w3,[x8,#0x30]
 str w1,[x8]
 mov w2,#8
1:
 ldr w3,[x8,#0x18]
 tbnz w3,#5,1b
 str w0,[x8]
 lsr x0,x0,#8
 subs w2,w2,#1
 b.ne 1b
2:
 ldr w3,[x8,#0x18]
 tbnz w3,#3,2b
 movz x0,#0x8400,lsl #16
 movk x0,#8
 hvc #0
 wfi
.balign 16
payload:
.incbin "{image}"
payload_end:
"""


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def machine(emulator):
    return [emulator, "-M", "virt", "-cpu", "cortex-a53", "-display", "none", "-monitor", "none",
            "-serial", "stdio", "-nic", "none"]


def boot(emulator, image):
    # QEMU enters the raw image without a usable stack. Keep the compiled bytes intact.
    boot_image = image.with_suffix(".boot")
    start = struct.pack("<4I", 0xd2a80200, 0x9100001f, 0xd503201f, 0xd503201f)
    boot_image.write_bytes(start + image.read_bytes())
    command = [*machine(emulator), "-kernel", boot_image]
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
            require(data == EXPECTED, (bytes(data), EXPECTED))
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()


def verified(image, receipt, profile, *, indirect_calls=0):
    raw = image.read_bytes()
    report = json.loads(receipt.read_bytes(), object_pairs_hook=unique_fields)
    require(isinstance(report, dict), report)
    require(report.get("target") == TARGET and report.get("release") is bool(profile)
            and report.get("backend_verified") is True, report)
    require(report.get("artifact_sha256") == hashlib.sha256(raw).hexdigest(), report)
    counts = {"artifact_bytes": len(raw), "verified_syscalls": 0, "reachable_extern_count": 0,
              "verified_indirect_calls": indirect_calls}
    require(all(type(report.get(key)) is int and report[key] == value for key, value in counts.items()), report)
    functions, instructions = report.get("verified_functions"), report.get("verified_instructions")
    require(type(functions) is int and functions > 1, report)
    require(type(instructions) is int and 0 < instructions * 4 < len(raw), report)
    return report


def build_payload(qq, work, profile, name, program, *, indirect_calls=0):
    source, image, receipt = (work / f"{name}.{ext}" for ext in ("qq", "bin", "json"))
    source.write_text(program)
    subprocess.run([qq, "build", "--freestanding", "--verify-output", "--receipt", receipt,
                    "-t", TARGET, *profile, "-o", image, source], check=True, timeout=30)
    report = verified(image, receipt, profile, indirect_calls=indirect_calls)
    shim, boot_image = image.with_suffix(".S"), image.with_suffix(".boot")
    shim.write_text(TRAP_SHIM.format(image=image))
    subprocess.run(["clang", "--target=aarch64-none-elf", "-nostdlib", "-fuse-ld=lld",
                    "-Wl,--oformat=binary,-Ttext=0x40080000,-e,_start", shim, "-o", boot_image],
                   check=True, timeout=30)
    require(boot_image.read_bytes().endswith(image.read_bytes()), "payload changed by boot shim")
    return boot_image, report


def observe(emulator, image, label, operands, outcome):
    data = image.with_suffix(".input")
    data.write_bytes(struct.pack("<QI", *operands))
    command = [*machine(emulator), "-no-reboot", "-kernel", image, "-device",
               f"loader,file={data},addr={INPUT:#x},force-raw=on"]
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=10)
    expected = struct.pack("<cQ", *outcome)
    require(result.stdout == expected, (label, result.stdout.hex(), expected.hex(), result.stderr))


def check_traps(qq, work, profile, emulator):
    image, report = build_payload(qq, work, profile, "bounds-and-division", RAM_CHECKS)
    require(type(report.get("bounds_retained")) is int and report["bounds_retained"] == 1, report)
    for label, operands, outcome in (
        ("in bounds", (2, 0), (b"R", 0x8899AABBCCDDEEFF)),
        ("at bounds", (3, 0), (b"T", 0x05)),
        ("maximum index", (0xFFFFFFFFFFFFFFFF, 0), (b"T", 0x05)),
        ("nonzero divisor", (7, 1), (b"R", 0xFFFFFFFFFFFFFFF0 // 7)),
        ("wide divisor", (0x100000000, 1), (b"R", 0xFFFFFFFF)),
        ("zero divisor", (0, 1), (b"T", 0x10)),
    ):
        observe(emulator, image, label, operands, outcome)
    for value, outcome in ((41, (b"R", 42)), (0xFFFFFFFFFFFFFFFF, (b"T", 0x11))):
        label = f"checked initializer {value}"
        image, _ = build_payload(qq, work, profile, f"init-{value}", CHECKED_INIT.format(value=value))
        observe(emulator, image, label, (0, 0), outcome)


def check_allocator_grants(qq, work, profile, emulator):
    image, _ = build_payload(qq, work, profile, "allocator-grants", ALLOCATOR_GRANTS, indirect_calls=1)
    for label, operands, expected in (
        ("short grant", (1, 0), "S"),
        ("exact grant", (2, 0), "+"),
        ("oversized grant", (3, 0), "+"),
        ("denied empty request", (1, 1), "S"),
        ("present empty grant", (0, 1), "+"),
        ("oversized empty grant", (3, 1), "+"),
    ):
        observe(emulator, image, label, operands, (b"R", ord(expected)))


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
        require(image.read_bytes() == plain, "verification changed the image")
        verified(image, receipt, profile)
        if emulator:
            boot(emulator, image)
            check_traps(qq, work, profile, emulator)
            check_allocator_grants(qq, work, profile, emulator)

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
            require(result.returncode == 1 and error in result.stderr, result)
            require(previous == (image.read_bytes(), receipt.read_bytes()), "build rejection changed the outputs")
        small_cmd = [*build, *verify, *profile, "--stack-limit", "1", source]
        small = subprocess.run(small_cmd, capture_output=True, timeout=30)
        require(small.returncode == 1 and b"error[E136]" in small.stderr, small)
        require(previous == (image.read_bytes(), receipt.read_bytes()), "stack rejection changed the outputs")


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
        print("PASS QEMU Cortex-A53 PL011 UART and traps 0x05, 0x10 and 0x11 in debug and release")
        print("PASS QEMU Cortex-A53 allocator grants, including zero-capacity requests, in debug and release")
    print("PASS AArch64 raw receipts and rejected opcode, host I/O and stack below the required limit")


if __name__ == "__main__":
    main()
