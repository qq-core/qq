#!/usr/bin/env python3
"""Check executed AArch64 MMIO widths and barriers on QEMU virt."""

import argparse
import json
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory

from direct_host import unique_fields
from test_thumbv7em import ROOT, run
from test_volatile_mmio import ACCESS, A64, EXECUTED_PC, ROUTE, ROUTER, build, device_register
from verify_receipts import check_receipt_schema

KERNEL = 0x40080000
DSB_SY = 0xD5033F9F
BAUD = A64.tx + 0x24
PRIORITY = 0x8000420
STACK_LIMIT = 4096

SOURCE = f"""main() int uses mem mmio:
 volatile_store({A64.control:#x} as *word,{A64.enable})
 volatile_store({BAUD:#x} as *i16,-16224)
 h=volatile_load({BAUD:#x} as const *i16) as int
 uh=volatile_load({BAUD:#x} as const *half) as uint
 volatile_store({PRIORITY:#x} as *i32,-2139062144)
 w=volatile_load({PRIORITY:#x} as const *i32) as int
 uw=volatile_load({PRIORITY:#x} as const *word) as uint
 volatile_store({PRIORITY + 1:#x} as *i8,-96)
 b=volatile_load({PRIORITY + 1:#x} as const *i8) as int
 ub=volatile_load({PRIORITY + 1:#x} as const *byte) as uint
 volatile_store({ROUTER:#x} as *uint,{ROUTE:#x})
 route=volatile_load({ROUTER:#x} as const *uint)
 good=h==-16224&&uh==0xc0a0&&w==-2139062144&&uw==0x80808080&&b==-96&&ub==0xa0&&route=={ROUTE:#x}
 volatile_store({A64.tx:#x} as *word,if good: '+' else: '?')
 0
"""


def expected():
    store, unsigned, signed = range(3)
    yield "write", A64.control, A64.enable, 4, 4, store
    # QEMU's PL011 model reports a 4-byte device access for the CPU's halfword access.
    for addr, value, device_width, cpu_width in (
        (BAUD, 0xc0a0, 4, 2), (PRIORITY, 0x80808080, 4, 4), (PRIORITY + 1, 0xa0, 1, 1),
    ):
        yield "write", addr, value, device_width, cpu_width, store
        yield "read", addr, value, device_width, cpu_width, signed
        yield "read", addr, value, device_width, cpu_width, unsigned
    yield "write", ROUTER, ROUTE, 8, 8, store
    yield "read", ROUTER, ROUTE, 8, 8, unsigned
    yield "write", A64.tx, ord("+"), 4, 4, store


def collect(work):
    command = [*A64.machine, "-display", "none", "-monitor", "none", "-serial", "stdio", "-nic", "none",
               "-no-reboot", "-kernel", "image.bin", "-singlestep", "-d", "exec,nochain", "-D", "trace",
               "-trace", "enable=memory_region_ops_read", "-trace", "enable=memory_region_ops_write"]
    result = subprocess.run(command, cwd=work, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    if (result.returncode, result.stdout, result.stderr) != (0, b"+", b""):
        raise AssertionError(result)
    return (work / "trace").read_text()


def executed_accesses(code, base, trace):
    prior = pc = next_barrier = None
    for line in trace.splitlines():
        if step := EXECUTED_PC.match(line):
            prior, pc = pc, int(step[1], 16)
            if next_barrier is not None and pc != next_barrier:
                raise AssertionError(f"Expected trailing MMIO barrier at {next_barrier:#x}, saw {pc:#x}")
            next_barrier = None
        elif match := ACCESS.search(line):
            op, addr, value, size = match.groups()
            addr = int(addr, 16)
            if not device_register(A64, addr):
                continue
            if pc is None or pc & 3 or not base + 4 <= pc < base + len(code) - 4:
                raise AssertionError(f"MMIO event outside the verified payload at {pc}: {line}")
            before, insn, after = struct.unpack_from("<III", code, pc - base - 4)
            if prior != pc - 4 or next_barrier is not None or before != DSB_SY or after != DSB_SY:
                raise AssertionError(f"Expected one access between two executed MMIO barriers at {pc:#x}: {line}")
            if insn & 0x3b000000 != 0x39000000:
                raise AssertionError(f"Unexpected MMIO instruction at {pc:#x}: {insn:#x}")
            next_barrier = pc + 4
            yield op, addr, int(value, 16), int(size), 1 << (insn >> 30), (insn >> 22) & 3
    if next_barrier is not None:
        raise AssertionError(f"Trace stopped before the trailing MMIO barrier at {next_barrier:#x}")


def verify(work, compiler, profile):
    work.mkdir()
    (work / "main.qq").write_text(SOURCE)
    flags = ("build", "--freestanding", f"--{profile}")
    build(work, compiler, A64, (*flags, "--stack-limit", str(STACK_LIMIT)))
    artifact = work / "raw.bin"
    report = json.loads((work / "receipt.json").read_bytes(), object_pairs_hook=unique_fields)
    check_receipt_schema(report, artifact, A64.target, True, stack_limit=STACK_LIMIT)
    if (report["release"] is not (profile == "release") or
            any(report[key] for key in ("verified_syscalls", "verified_indirect_calls", "reachable_extern_count"))):
        raise AssertionError(report)
    raw = artifact.read_bytes()
    size = report["verified_instructions"] * 4
    if size > len(raw):
        raise AssertionError(f"Receipt instruction count exceeds the {len(raw)}-byte payload")
    run(work, compiler, *flags, "-t", A64.target, "main.qq", "-o", "plain.bin", "--receipt", "plain.json")
    plain = work / "plain.bin"
    baseline = json.loads((work / "plain.json").read_bytes(), object_pairs_hook=unique_fields)
    check_receipt_schema(baseline, plain, A64.target, False)
    if baseline["release"] != report["release"] or raw != plain.read_bytes():
        raise AssertionError("Verification changed the AArch64 payload or profile")
    base = KERNEL + (work / "image.bin").stat().st_size - len(raw)
    actual = list(executed_accesses(raw[:size], base, collect(work)))
    want = list(expected())
    if actual != want:
        raise AssertionError(f"{profile} AArch64 MMIO access mismatch\nexpected {want}\nreceived {actual}")
    print(f"PASS AArch64 QEMU {profile} 8-, 16-, 32- and 64-bit volatile accesses with executed barriers")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="qq-a64-mmio-") as tmp:
        for profile in ("debug", "release"):
            verify(Path(tmp) / profile, args.qq.resolve(), profile)
