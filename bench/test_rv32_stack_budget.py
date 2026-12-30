#!/usr/bin/env python3
"""Check that RV32 raw stack limits cover startup and the compiler's call frames."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile

from direct_host import unique_fields
from test_rv32_raw_entry import INPUT, LOAD
from verify_receipts import STACK_KEYS, check_receipt_schema

ROOT = Path(__file__).resolve().parents[1]
TOP = 0x80100000
SP = re.compile(r"\bx2/sp\s+([0-9a-f]{8})\b")
ARGS = """_mix(a,b,c,d,e,f,g,h uint) uint:
 ((a^b)+(c^d)) * ((e^f)+(g^h))

main() uses mem mmio:
 trust { asm_u32(0x0330000f) }
 x=load(0x80401000 as const *uint)
 y uint=0
 for i .. (x&1)+2:
  v=x+i
  y+=_mix(v,v+1,v+2,v+3,v+4,v+5,v+6,v+7)^v
 expected=if x==40: 425 else: 5454
 if y==expected: store(0x100000 as *word,0x5555)
 else: store(0x100000 as *word,0x00013333)
"""
INIT = """_sample(a const []byte,x uint) uint:
 ((a[0] as uint) <<8)|(a[2303] as uint)|x

_seed(x uint) uint:
 block byte[2304]
 block[0]=x as byte
 block[2303]=(x+1) as byte
 _sample(block[..],x)

mut _cache uint=_seed(125)

main() uses mem mmio state:
 if _cache==0x7d7f: store(0x100000 as *word,0x5555)
 else: store(0x100000 as *word,0x00013333)
"""

DIVISION = """_signed_ok(n,d,q,r int) bool: n/d==q&&n%d==r

main() uses mem mmio:
 d=load(0x80401000 as const *uint) as int
 q=if d==7: -428571429 else: 230769231
 if _signed_ok(-3000000007,d,q,-4): store(0x100000 as *word,0x5555)
 else: store(0x100000 as *word,0x00013333)
"""
INLINE = """main() uses mem mmio:
 trust { asm_u32(0x00128293) }
 store(0x100000 as *word,0x5555)
"""


WIDE_BYTES = 67808
WIDE_FRAME = f"""_sample(n uint) uint:
 values byte[{WIDE_BYTES}]
 values[0]=41
 values[{WIDE_BYTES - 1}]=77
 values[n] as uint

main() uses mem mmio:
 n=load({INPUT:#x} as const *uint)
 actual=_sample(n)
 expected=if n==0: 41 elif n=={WIDE_BYTES - 1}: 77 else: 0
 if actual==expected: store(0x100000 as *word,0x5555)
 else: store(0x100000 as *word,0x00013333)
"""


def observe(qemu, image, report, work, value):
    trace = work / ("sp-reset.trace" if value is None else f"sp-{value}.trace")
    extent = report["verified_instructions"] * 4
    cmd = [qemu, "-M", "virt", "-bios", "none", "-display", "none", "-monitor", "none", "-serial", "none",
           "-no-reboot", "-kernel", image,
           "-singlestep", "-d", "cpu,nochain", "-dfilter", f"{LOAD:#x}+{extent:#x}", "-D", trace]
    if value is not None:
        data = work / "input.bin"
        data.write_bytes(struct.pack("<Q", value))
        cmd += ["-device", f"loader,file={data},addr={INPUT:#x},force-raw=on"]
    result = subprocess.run(cmd, capture_output=True, timeout=15)
    if result.returncode != 0 or result.stdout or result.stderr:
        raise AssertionError(result)
    sp = [int(raw, 16) for raw in SP.findall(trace.read_text())]
    if not sp or sp[0] != 0 or TOP not in sp or any(p != 0 and not LOAD <= p <= TOP for p in sp):
        raise AssertionError(f"invalid QEMU stack trace: {trace}")
    return TOP - min(p for p in sp if p)


def check(compiler, qemu, work, profile, name, program, inputs, *, initial_limit=65536):
    work.mkdir(parents=True)
    source = work / f"{name}.qq"
    image, receipt = work / "image.bin", work / "image.json"
    source.write_text(program)
    target = "riscv32-raw" if profile == "debug" else "rv32-raw"
    cmd = [compiler, "build", f"--{profile}", "--freestanding", "-t", target, "-o", image, source]
    receipted = [*cmd, "--receipt", receipt]
    verified = [*receipted, "--verify-output"]
    subprocess.run(cmd, check=True, timeout=60)
    raw = image.read_bytes()
    subprocess.run(verified, check=True, timeout=60)
    if image.read_bytes() != raw:
        raise AssertionError("verification changed the raw payload")
    ordinary = json.loads(receipt.read_bytes(), object_pairs_hook=unique_fields)
    check_receipt_schema(ordinary, image, "riscv32-raw", True)
    if ordinary.keys() & STACK_KEYS:
        raise AssertionError(f"stack fields without a limit: {ordinary}")
    subprocess.run([*verified, "--stack-limit", str(initial_limit)], check=True, timeout=60)
    report = json.loads(receipt.read_bytes(), object_pairs_hook=unique_fields)
    check_receipt_schema(report, image, "riscv32-raw", True, stack_limit=initial_limit)
    if image.read_bytes() != raw or {k: v for k, v in report.items() if k not in STACK_KEYS} != ordinary:
        raise AssertionError(f"stack limit changed verification: {report}")
    if report["release"] != (profile == "release") or 4 * report["verified_instructions"] > len(raw):
        raise AssertionError(f"unexpected raw receipt: {report}")
    if any(report[k] for k in ("reachable_extern_count", "verified_syscalls", "verified_indirect_calls")):
        raise AssertionError(f"unexpected calls in raw payload: {report}")
    peak = report["machine_stack_peak_bytes"]
    if peak <= 0:
        raise AssertionError(f"missing stack use: {report}")

    subprocess.run([*receipted, "--stack-limit", str(peak)], check=True, timeout=60)
    before = receipt.read_bytes()
    exact = json.loads(before, object_pairs_hook=unique_fields)
    check_receipt_schema(exact, image, "riscv32-raw", True, stack_limit=peak)
    if image.read_bytes() != raw or exact != {**report, "machine_stack_limit_bytes": peak}:
        raise AssertionError(f"unexpected exact-limit build: {exact}")
    for bounded in (cmd, verified):
        rejected = subprocess.run([*bounded, "--stack-limit", str(peak - 1)], capture_output=True, timeout=60)
        diagnostic = f"error[E136]: RV32 machine stack bound is {peak} bytes".encode()
        if rejected.returncode != 1 or diagnostic not in rejected.stderr:
            raise AssertionError(rejected)
        if (image.read_bytes(), receipt.read_bytes()) != (raw, before):
            raise AssertionError("stack limit rejection changed existing outputs")

    if qemu:
        for value in inputs:
            observed = observe(qemu, image, report, work, value)
            if observed != peak:
                raise AssertionError((name, profile, value, observed, peak))
        print(f"PASS RV32 QEMU {profile} {name} peak {peak}, rejected {peak - 1} and preserved both outputs")
    else:
        print(f"PASS RV32 {profile} {name} stack boundary {peak}, QEMU unavailable")
    return peak


def check_inline(compiler, qemu, work, profile):
    work.mkdir()
    source, image, receipt = work / "inline.qq", work / "image.bin", work / "image.json"
    source.write_text(INLINE)
    cmd = [compiler, "build", f"--{profile}", "--freestanding", "--verify-output", "--receipt", receipt,
           "-t", "riscv32-raw", "-o", image, source]
    subprocess.run(cmd, check=True, timeout=60)
    raw, checked = image.read_bytes(), receipt.read_bytes()
    if qemu and observe(qemu, image, json.loads(checked, object_pairs_hook=unique_fields), work, None) < 16:
        raise AssertionError("inline fixture did not enter the raw stack frame")
    result = subprocess.run([*cmd, "--stack-limit", "4096"], capture_output=True, timeout=60)
    diagnostic = b"RV32 stack verification cannot account for these inline instructions"
    if result.returncode != 1 or diagnostic not in result.stderr:
        raise AssertionError(result)
    if (image.read_bytes(), receipt.read_bytes()) != (raw, checked):
        raise AssertionError("inline stack rejection changed existing outputs")
    print(f"PASS RV32 {profile} keeps ordinary verification and rejects unmodeled inline code with a cap")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--require-qemu", action="store_true")
    args = parser.parse_args()
    qemu = shutil.which("qemu-system-riscv32")
    if args.require_qemu and not qemu:
        parser.error("qemu-system-riscv32 is required")
    os.environ["QQ_STD"] = str(ROOT / "std")
    compiler = args.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq-rv32-stack-") as temp:
        root = Path(temp).resolve()
        for profile in ("debug", "release"):
            cases = (("outgoing-args", ARGS, (40, 125)), ("initializer", INIT, (None,)),
                     ("signed-division", DIVISION, (7, (1 << 64) - 13)))
            for name, program, inputs in cases:
                check(compiler, qemu, root / profile / name, profile, name, program, inputs)
            wide = check(compiler, qemu, root / profile / "wide-frame", profile,
                         "wide-frame", WIDE_FRAME, (0, WIDE_BYTES - 1), initial_limit=131072)
            if wide < WIDE_BYTES:
                raise AssertionError(f"wide frame reported only {wide} bytes")
            check_inline(compiler, qemu, root / profile / "inline", profile)


if __name__ == "__main__":
    main()
