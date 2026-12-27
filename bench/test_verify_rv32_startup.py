#!/usr/bin/env python3
"""Replay RV32 initializer receipts and check wide results at reset and on return."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner, unique_fields
from test_rv32_raw_entry import CHECKED_ADD, INPUT, LOAD, MAX, ROOT, STARTUP, WFI, observe, raw_emulator
from verify_receipts import COUNTERS, KEYS, build_probe, check_receipt_schema, replay_counts

TARGET = "riscv32-raw"

WIDE = f"""\
_next(n uint) uint!empty:
 if n==0: fail empty
 n+1

_pick(n uint) ?uint: _next(n) !empty: return none

mut fallback=0x897654321

main() uint uses mem state:
 n=load({INPUT:#x} as const *uint)
 _pick(n) ??fallback
"""


def initializer_data(raw: bytes) -> bytes:
    # A nonzero final instruction precedes the padding and the single zeroed uint slot.
    code_end = (len(raw.rstrip(b"\0")) + 3) & ~3
    if not code_end or ((code_end + 7) & ~7) + 8 != len(raw):
        raise ValueError("unexpected RV32 initializer data boundary")
    return raw[code_end:]


def checked_image(compiler, probe, work, profile, program):
    work.mkdir()
    source = work / "initializer.qq"
    source.write_text(program, encoding="utf-8")
    build = [compiler, "build", f"--{profile}", "--freestanding", "-t", TARGET, source, "--receipt", "-"]

    def emit(name, verified):
        path = work / name
        flags = ["--verify-output"] if verified else []
        data = subprocess.check_output([*build, *flags, "-o", path], timeout=30)
        report = json.loads(data, object_pairs_hook=unique_fields)
        check_receipt_schema(report, path, TARGET, verified)
        return path, report

    image, report = emit("initializer.bin", True)
    if (report["release"] is not (profile == "release") or report["reachable_extern_count"]
            or report["verified_syscalls"] or report["verified_indirect_calls"]):
        raise ValueError(f"unexpected RV32 initializer receipt for {work.name}")
    raw = image.read_bytes()
    replay_counts(probe, TARGET, image, report, raw_data=initializer_data(raw))
    plain, ordinary = emit("plain.bin", False)
    if plain.read_bytes() != raw:
        raise ValueError(f"verification changed the RV32 initializer image for {work.name}")
    for key in sorted(KEYS.difference(COUNTERS, {"backend_verified"})):
        if report[key] != ordinary[key]:
            raise ValueError(f"verification changed {key} for {work.name}")
    return image


def check_wide(emulator, image):
    # Distinguish a caught error from a present zero, and carry into the high result register.
    cases = ((0, 0x897654321), (MAX, 0),
             (0x1234567800000001, 0x1234567800000002), (0x12345678FFFFFFFF, 0x1234567900000000))
    for value, expected in cases:
        for called in (False, True):
            pc, opcode, regs = observe(emulator, image, image.parent, value, called)
            result = regs["a0"] | (regs["a1"] << 32)
            if (opcode, result, regs["sp"], regs["ra"]) != (WFI, expected, 0x80100000, LOAD + 12 if called else 0):
                raise ValueError(f"{image.parent.name} input {value:#x} called={called}: {opcode:#x} {regs}")
            if called and pc != LOAD + 12:
                raise ValueError(f"{image.parent.name} returned to {pc:#x} instead of the caller")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    emulator = raw_emulator(parser, args.require_emu)
    os.environ["QQ_STD"] = str(ROOT / "std")
    with tempfile.TemporaryDirectory(prefix="qq-rv32-startup-receipts-") as name:
        tmp = Path(name).resolve()
        qq = args.qq.resolve()
        direct = direct_runner("x86_64-linux", ROOT) == ()
        probe = build_probe(qq, ROOT, tmp, os.environ, direct=direct)
        for profile in ("debug", "release"):
            # Success, outer catch and propagation from an argument evaluated before the call.
            for value in (41, 0, MAX):
                program = CHECKED_ADD + "\n" + STARTUP.format(value=value)
                checked_image(qq, probe, tmp / f"{profile}-{value}", profile, program)
            image = checked_image(qq, probe, tmp / f"{profile}-wide", profile, WIDE)
            print(f"PASS {profile} replayed four RV32 initializer receipts and matched ordinary builds")
            if emulator:
                check_wide(emulator, image)
                print(f"PASS {profile} QEMU wide optional results at reset and on return")


if __name__ == "__main__":
    main()
