#!/usr/bin/env python3
"""Replay RV32 initializer receipts and check wide results at reset and on return."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner, unique_fields
from test_rv32_raw_entry import (
    CHECKED_ADD, EBREAK, INPUT, LOAD, MAX, OVERFLOW, ROOT, STARTUP, WFI, observe, raw_emulator,
)
from verify_output import run_probe, rv32_words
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

FALLIBLE = CHECKED_ADD + f"""
mut fallback=0x897654321

main() uint!overflow uses mem state:
 n=load({INPUT:#x} as const *uint)
 next=_checked_add(n,1) !overflow: return fallback
 _checked_add(next,1)?
"""

MIXED_CALL = f"""\
mut ledger uint=0

_mix(a,b,c,d,e,f,g word,h uint,i word,j uint) uint uses state:
 ledger+=(a+2*b+3*c+4*d+5*e+6*f+7*g+8*i) as uint
 (h^j)+ledger

main() uint uses mem state:
 value=load({INPUT:#x} as const *uint)
 _mix(1,2,3,4,5,6,7,value,9,0x123456789abcdef0)
"""

ROW = f"""\
struct Row: a,b,c uint
mut count uint=0
_stamp(d uint) uses state: count=count*10+d
_maybe(n uint) ?Row: if n==0: none else: Row{{1,n,5}}

_row(n uint) Row uses state:
 _stamp(1)
 _maybe(n) ??Row{{13,17,21}}

main() uint uses mem state:
 v=_row(load({INPUT:#x} as const *uint))
 v.a+v.b+v.c+count
"""


def check_join(probe, tmp):
    # Save ra. One arm puts a frame address in t0 and the other clears t0.
    head = (0xff010113, 0x00112623, 0x00051663, 0x00410293, 0x0080006f, 0x00000293)
    # Store through a1, restore ra and return.
    tail = (0x0005a023, 0x00c12083, 0x01010113, 0x00008067)
    reject = "untracked store may overwrite RV32 saved register"
    clear, copy, ret = 0x00000293, 0x00028313, 0x00008067
    indirect = 0x000300e7  # jalr ra, t1
    call_error = f"RV32 call may overwrite a saved register at offset {4 * len(head):#x}"
    for name, body, callee, expected in (
        ("overwrite", (clear,), (), None),
        ("read_modify", (0x00428293, clear), (), reject),
        ("store_base", (0x0002a023, clear), (), reject),
        ("store_value", (0x00512023, clear), (), reject),
        ("propagate", (copy, clear, 0x00000313), (), reject),
        ("both_dead", (0x00051463, 0x00100073, clear), (), None),
        ("taken_read", (0x00051463, clear, copy, clear), (), reject),
        ("fallthrough_read", (0x00051463, copy, clear), (), reject),
        ("direct", (0x018000ef, clear), (clear, ret), None),
        ("callee_read", (0x018000ef, clear), (copy, clear, ret), reject),
        # A live frame address reaches the unknown callee before the store.
        ("indirect", (indirect, clear), (), call_error),
        ("indirect_store", (clear, indirect), (), reject),
    ):
        data = rv32_words(*head, *body, *tail, *callee)
        run_probe(probe, TARGET, data, tmp, name, expected, len(data))
    # Clearing t0 permits the call. Its result in a1 is still unknown.
    data = rv32_words(*head, clear, indirect, *tail[1:])
    run_probe(probe, TARGET, data, tmp, "indirect_return", None, len(data))
    # The same register can hold different offsets at a join.
    offsets = (*head[:-1], 0x00810293)
    for name, body, expected in (("offset_dead", (clear,), None), ("offset_read", (copy, clear), reject)):
        data = rv32_words(*offsets, *body, *tail)
        run_probe(probe, TARGET, data, tmp, name, expected, len(data))


# Preserve a present zero and carry into the high word of an optional result.
WIDE_CASES = ((0, 0x897654321), (MAX, 0),
              (0x1234567800000001, 0x1234567800000002), (0x12345678FFFFFFFF, 0x1234567900000000))

# The first addition catches overflow. The second can return the error tag as data in a1 or propagate it in a2.
FALLIBLE_CASES = ((MAX, 0x897654321), ((OVERFLOW << 32) - 2, OVERFLOW << 32), (MAX - 1, None))


# Seven words leave a7 for the low half of value. The high half and the last two arguments use the stack.
# Distinct results cover high bits, carry from the low half and full-width wraparound.
MIXED_CASES = ((0, 0x123456789ABCDFC4), (0xFFFFFFFF, 0x12345678654321E3),
               (0x100000000, 0x123456799ABCDFC4), (0x123456786543210F, 0x1000000D3),
               (0xEDCBA987654321DC, 0))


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


def check_wide(emulator, image, cases, *, fallible):
    raw = image.read_bytes()
    code_end = LOAD + len(raw) - len(initializer_data(raw))
    for value, expected in cases:
        for called in (False, True):
            pc, opcode, regs = observe(emulator, image, image.parent, value, called)
            detail = f"{image.parent.name} input {value:#x} called={called} pc={pc:#x} opcode={opcode:#x} {regs}"
            reached = pc == LOAD + 12 if called else LOAD <= pc < code_end
            if not reached or (regs["sp"], regs["ra"]) != (0x80100000, LOAD + 12 if called else 0):
                raise ValueError(f"unexpected RV32 return state for {detail}")
            if expected is None:
                terminal = opcode == WFI if called else (opcode, regs["a0"]) == (EBREAK, 0x11)
                if not terminal or regs["a2"] != OVERFLOW:
                    raise ValueError(f"expected propagated overflow for {detail}")
                continue
            result = regs["a0"] | (regs["a1"] << 32)
            if opcode != WFI or result != expected or (fallible and regs["a2"] != 0):
                raise ValueError(f"expected successful result {expected:#x} for {detail}")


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
        check_join(probe, tmp)
        for profile in ("debug", "release"):
            # Success, outer catch and propagation from an argument evaluated before the call.
            for value in (41, 0, MAX):
                program = CHECKED_ADD + "\n" + STARTUP.format(value=value)
                checked_image(qq, probe, tmp / f"{profile}-{value}", profile, program)
            wide = checked_image(qq, probe, tmp / f"{profile}-wide", profile, WIDE)
            fallible = checked_image(qq, probe, tmp / f"{profile}-fallible", profile, FALLIBLE)
            mixed = checked_image(qq, probe, tmp / f"{profile}-mixed", profile, MIXED_CALL)
            row = checked_image(qq, probe, tmp / f"{profile}-row", profile, ROW)
            cleanup = ROW.replace(" _stamp(1)", " defer: _stamp(8)\n _stamp(1)")
            deferred = checked_image(qq, probe, tmp / f"{profile}-deferred", profile, cleanup)
            print(f"PASS {profile} replayed eight RV32 receipts and matched ordinary builds")
            if emulator:
                check_wide(emulator, row, ((0, 52), (0x100000001, 0x100000008)), fallible=False)
                check_wide(emulator, deferred, ((0, 69), (0x100000001, 0x100000019)), fallible=False)
                check_wide(emulator, wide, WIDE_CASES, fallible=False)
                check_wide(emulator, fallible, FALLIBLE_CASES, fallible=True)
                print(f"PASS {profile} QEMU wide optional and fallible results at reset and on return")
                check_wide(emulator, mixed, MIXED_CASES, fallible=False)
                print(f"PASS {profile} QEMU mixed register and stack arguments at reset and on return")


if __name__ == "__main__":
    main()
