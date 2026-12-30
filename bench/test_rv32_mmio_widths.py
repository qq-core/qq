#!/usr/bin/env python3
"""Check RV32 signed MMIO loads, widths and executed fences on QEMU virt."""

import argparse
import json
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory

from direct_host import unique_fields
from test_thumbv7em import ROOT, build_raw, run
from test_volatile_mmio import ACCESS, EXECUTED_PC, RV, device_register
from verify_receipts import check_receipt_schema

BASE = 0x80000000
FENCE = 0x0ff0000f
DATA, SELECT, PRIORITY = 0x10100000, 0x10100008, 0x0c000028
REGISTERS = {DATA, SELECT, PRIORITY}
FORMS = {
    "read": (0x03, {1: "LH", 2: "LW", 5: "LHU"}),
    "write": (0x23, {0: "SB", 1: "SH", 2: "SW"}),
}
PAYLOAD = bytes.fromhex("34 92 78 96 78 56 bc 9a 11 22 33 84")

# Entries in the fw_cfg directory are eight metadata bytes followed by a 56-byte name.
SOURCE = f"""const DATA={DATA:#x}
const SELECT={SELECT:#x}

_find() half uses mem mmio:
 volatile_store(SELECT as *half,0x1900)
 count=bswap32(volatile_load(DATA as const *word))
 if count>256: return 0
 for _..(count as uint):
  size=bswap32(volatile_load(DATA as const *word))
  selector=volatile_load(DATA as const *half)
  _=volatile_load(DATA as const *half)
  left=volatile_load(DATA as const *word)
  right=volatile_load(DATA as const *word)
  if size==12&&left==0x2f74706f&&right==0x7171: return selector
  for _..12: _=volatile_load(DATA as const *word)
 0

main() int uses mem mmio:
 selector=_find()
 if selector==0:
  volatile_store(0x100000 as *word,0x5555)
  return 1
 volatile_store(SELECT as *half,selector)
 hs=volatile_load(DATA as const *i16) as int
 hu=volatile_load(DATA as const *half) as uint
 ws=volatile_load(DATA as const *i32) as int
 wu=volatile_load(DATA as const *word) as uint
 volatile_store({PRIORITY:#x} as *word,5)
 p=volatile_load({PRIORITY:#x} as const *word)
 volatile_store({PRIORITY:#x} as *word,0)
 good=hs==-28108&&hu==0x9678&&ws==-1698933128&&wu==0x84332211&&p==5
 volatile_store({RV.tx:#x} as *byte,if good: '+' else: '?')
 volatile_store(0x100000 as *word,0x5555)
 0
"""

# QEMU traces the big-endian device values before the swap for the guest.
EXPECTED = [
    ("read", DATA, 0x3492, 2, "LH"), ("read", DATA, 0x7896, 2, "LHU"),
    ("read", DATA, 0x7856bc9a, 4, "LW"), ("read", DATA, 0x11223384, 4, "LW"),
    ("write", PRIORITY, 5, 4, "SW"), ("read", PRIORITY, 5, 4, "LW"),
    ("write", PRIORITY, 0, 4, "SW"), ("write", RV.tx, ord("+"), 1, "SB"),
]


def collect(work, extra_args=()):
    command = [*RV.machine, *extra_args, "-fw_cfg", "name=opt/qq,file=fw.bin", "-display", "none",
               "-monitor", "none", "-serial", "stdio", "-no-reboot", "-kernel", "raw.bin",
               "-singlestep", "-d", "exec,nochain", "-D", "trace", "-trace", "enable=memory_region_ops_read",
               "-trace", "enable=memory_region_ops_write"]
    result = subprocess.run(command, cwd=work, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    return result, (work / "trace").read_text()


def executed_accesses(code, trace):
    prior = pc = next_fence = None
    for line in trace.splitlines():
        if step := EXECUTED_PC.match(line):
            prior, pc = pc, int(step[1], 16)
            if next_fence is not None and pc != next_fence:
                raise AssertionError(f"Expected trailing MMIO fence at {next_fence:#x}, saw {pc:#x}")
            next_fence = None
        elif event := ACCESS.search(line):
            op, addr, value, size = event.groups()
            addr = int(addr, 16)
            if addr not in REGISTERS and not device_register(RV, addr):
                continue
            if pc is None or pc & 3 or not BASE + 4 <= pc < BASE + len(code) - 4:
                raise AssertionError(f"MMIO access outside the verified payload at {pc}: {line}")
            before, insn, after = struct.unpack_from("<III", code, pc - BASE - 4)
            if prior != pc - 4 or next_fence is not None or before != FENCE or after != FENCE:
                raise AssertionError(f"Expected one access between two executed MMIO fences at {pc:#x}: {line}")
            opcode, forms = FORMS[op]
            form = forms.get((insn >> 12) & 7)
            if insn & 0x7f != opcode or form is None:
                raise AssertionError(f"Unexpected MMIO instruction {insn:#x} at {pc:#x}")
            next_fence = pc + 4
            yield op, addr, int(value, 16), int(size), form
    if next_fence is not None:
        raise AssertionError(f"Trace stopped before the trailing MMIO fence at {next_fence:#x}")


def check_trace(raw, result, trace):
    if (result.returncode, result.stdout, result.stderr) != (0, b"+", b""):
        raise AssertionError(result)
    actual = list(executed_accesses(raw, trace))
    tail = actual[-len(EXPECTED):]
    if tail != EXPECTED:
        raise AssertionError(f"RV32 MMIO access mismatch\nexpected {EXPECTED}\nreceived {tail}")
    directory = actual[:-len(EXPECTED)]
    if len(directory) < 3:
        raise AssertionError("Missing fw_cfg directory accesses")
    header, *body, selection = directory
    if (header != ("write", SELECT, 0x19, 2, "SH") or
            any(op != "read" or addr != DATA or (size, form) not in ((2, "LHU"), (4, "LW"))
                for op, addr, _, size, form in body)):
        raise AssertionError("Unexpected fw_cfg directory accesses")
    op, addr, selector, size, form = selection
    if (op, addr, size, form) != ("write", SELECT, 2, "SH") or not 0x20 <= selector <= 0xffff:
        raise AssertionError(f"Unexpected fw_cfg file selection {selection}")
    return selector


def verify(work, compiler, profile, source=SOURCE, extra_args=()):
    work.mkdir()
    (work / "main.qq").write_text(source)
    (work / "fw.bin").write_bytes(PAYLOAD)
    flags = ("build", "--freestanding", f"--{profile}")
    raw = build_raw(work, compiler, RV.target, flags)
    report = json.loads((work / "receipt.json").read_bytes(), object_pairs_hook=unique_fields)
    check_receipt_schema(report, work / "raw.bin", RV.target, True)
    words = report["verified_instructions"]
    indirect = report["verified_indirect_calls"]
    if type(words) is not int or words * 4 != len(raw) or type(indirect) is not int or indirect != 0:
        raise AssertionError(report)
    run(work, compiler, *flags, "-t", RV.target, "main.qq", "-o", "plain.bin")
    if raw != (work / "plain.bin").read_bytes():
        raise AssertionError("Verification changed the RV32 payload")
    return check_trace(raw, *collect(work, extra_args))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="qq-rv32-mmio-") as tmp:
        for profile in ("debug", "release"):
            verify(Path(tmp) / profile, args.qq.resolve(), profile)
            print(f"PASS RV32 QEMU {profile} signed and unsigned fw_cfg loads, PLIC widths and executed fences")
