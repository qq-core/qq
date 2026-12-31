#!/usr/bin/env python3
"""Measure the verified raw payload's stack in Cortex-A53 QEMU."""

import argparse
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile

from direct_host import unique_fields
from test_a64_raw_boot import INPUT, TARGET, TRAP_SHIM, machine
from verify_receipts import STACK_KEYS, check_receipt_schema

LOAD, TOP = 0x40080000, 0x40100000
SP = re.compile(r"\bSP=([0-9a-f]{16})\b", re.IGNORECASE)

MIX = """_mix(a,b,c,d,e,f,g,h,i,j,k,l uint) uint:
 ((a^b)+(c^d)+(e^f)+(g^h))*((i^j)+(k^l))
"""

ARGS = f"""{MIX}
main() uint uses mem:
 n=load({INPUT:#x} as const *uint)
 s uint=0
 for i .. (n&1)+2:
  v=n+i
  s+=_mix(v,v+1,v+2,v+3,v+4,v+5,v+6,v+7,v+8,v+9,v+10,v+11)^v
 s
"""

INIT = f"""{MIX}
_sample(a const []byte,x uint) uint:
 ((a[0] as uint)<<8)|(a[4223] as uint)|x

_seed(x uint) uint:
 a byte[4224]
 a[0]=x as byte
 a[4223]=(x+1) as byte
 _sample(a[..],x)

mut _saved uint=_seed(125)

main() uint uses state:
 _saved+_mix(_saved,1,2,3,4,5,6,7,8,9,10,11)
"""

BOUNDS = f"""_pick(a const []byte,n,b,c,d,e,f,g,h,i,j,k uint) uint:
 (a[n] as uint)+(b^c)+(d^e)+(f^g)+(h^i)+(j^k)

main() uint uses mem:
 data byte[600]
 data[599]=101
 n=load({INPUT:#x} as const *uint)
 _pick(data[..],n,n+1,n+2,n+3,n+4,n+5,n+6,n+7,n+8,n+9,n+10)
"""


DISPATCH = f"""{MIX}
mut fallback uint=73

main() uint uses mem state:
 n=load({INPUT:#x} as const *uint)
 match n:
  0: 14
  1: 24
  2: 8
  3: 71
  4: 6
  5: _mix(n,4,n,7,n,6,n,n,n,6,n,1)
  _: fallback
"""


LEAF_MATCH = f"""choose(n uint) uint:
 match n:
  0: 22
  1: 10
  2: 34
  3: n
  4: 8
  5: 73
  _: n

main() uint uses mem:
 n=load({INPUT:#x} as const *uint)
 choose(n)^choose(n^1)
"""


BARRIER = """main() uint uses mmio:
 asm_u32(0xd5033f9f)
 17
"""


WIDE_BYTES = 67808
WIDE_FRAME = f"""_sample(n uint) uint:
 values byte[{WIDE_BYTES}]
 values[0]=41
 values[{WIDE_BYTES - 1}]=77
 values[n] as uint

main() uint uses mem: _sample(load({INPUT:#x} as const *uint))
"""


def expected_call(n):
    out = 0
    for v in range(n, n + 2 + (n & 1)):
        terms = [(v + i) ^ (v + i + 1) for i in range(0, 12, 2)]
        out += (sum(terms[:4]) * sum(terms[4:])) ^ v
    return out


def trace_stack(qemu, boot, first, nbytes, work, value, expected):
    trace = work / f"sp-{value}.log"
    cmd = [*machine(qemu), "-no-reboot", "-kernel", boot, "-singlestep",
           "-d", "cpu,nochain", "-dfilter", f"{first:#x}+{nbytes:#x}", "-D", trace]
    if value is not None:
        data = work / "input.bin"
        data.write_bytes(struct.pack("<Q", value))
        cmd += ["-device", f"loader,file={data},addr={INPUT:#x},force-raw=on"]
    run = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=25, check=True)
    if run.stdout != struct.pack("<cQ", *expected):
        raise AssertionError((value, expected, run))
    samples = [int(x, 16) for x in SP.findall(trace.read_text())]
    if not samples or samples[0] != TOP or any(not LOAD <= p <= TOP for p in samples):
        raise AssertionError(f"invalid QEMU stack trace: {trace}")
    return TOP - min(samples)


def read_receipt(image, receipt, profile, stack_limit=None):
    report = json.loads(receipt.read_bytes(), object_pairs_hook=unique_fields)
    check_receipt_schema(report, image, TARGET, True, stack_limit=stack_limit)
    if report["release"] != (profile == "release"):
        raise AssertionError(f"unexpected receipt profile: {report}")
    if report["verified_functions"] <= 1 or 4 * report["verified_instructions"] >= report["artifact_bytes"]:
        raise AssertionError(f"unexpected raw code extent: {report}")
    if any(report[k] for k in ("verified_syscalls", "verified_indirect_calls", "reachable_extern_count")):
        raise AssertionError(f"unexpected calls in raw payload: {report}")
    return report


def observe(compiler, qemu, work, profile, source, inputs):
    work.mkdir(parents=True)
    program, image, receipt = (work / name for name in ("input.qq", "payload.bin", "receipt.json"))
    program.write_text(source)
    cmd = [compiler, "build", "--freestanding", "-t", TARGET, "--receipt", receipt, "-o", image, program]
    cmd.append(f"--{profile}")
    subprocess.run(cmd, check=True, timeout=60)
    raw = image.read_bytes()
    verified_cmd = [*cmd, "--verify-output"]
    subprocess.run(verified_cmd, check=True, timeout=60)
    if image.read_bytes() != raw:
        raise AssertionError("verification changed the raw payload")
    plain = read_receipt(image, receipt, profile)
    if plain.keys() & STACK_KEYS:
        raise AssertionError(f"stack fields without a limit: {plain}")
    shim, boot = work / "entry.S", work / "boot.bin"
    shim.write_text(TRAP_SHIM.format(image=image.resolve()))
    subprocess.run(["clang", "--target=aarch64-none-elf", "-nostdlib", "-fuse-ld=lld",
                    f"-Wl,--oformat=binary,-Ttext={LOAD:#x},-e,_start", shim, "-o", boot],
                   check=True, timeout=30)
    boot_bytes = boot.read_bytes()
    if not boot_bytes.endswith(raw):
        raise AssertionError("QEMU boot shim changed the verified payload")
    first = LOAD + len(boot_bytes) - len(raw)
    samples = [trace_stack(qemu, boot, first, len(raw), work, value, expect) for value, expect in inputs]
    return cmd, verified_cmd, image, receipt, raw, plain, samples


def check_stack_schema(image, valid, peak):
    check_receipt_schema(valid, image, TARGET, True, stack_limit=peak)
    missing = {k: v for k, v in valid.items() if k not in STACK_KEYS}
    partial = {**missing, "machine_stack_limit_bytes": peak}
    bad = (missing, partial,
           {**valid, "machine_stack_peak_bytes": peak + 1},
           {**valid, "machine_stack_peak_bytes": True},
           {**valid, "machine_stack_exception_frames_excluded": False},
           {**valid, "machine_stack_extra": 0})
    for receipt in bad:
        try:
            check_receipt_schema(receipt, image, TARGET, True, stack_limit=peak)
        except ValueError:
            continue
        raise AssertionError(f"accepted malformed stack receipt: {receipt}")


def check_rejection(cmd, peak, name):
    failure = subprocess.run([*cmd, "--stack-limit", str(peak - 1)], capture_output=True, timeout=60)
    expected = f"exceeding --stack-limit {peak - 1}"
    if name in ("outgoing", "leaf-match"):
        expected = f"AArch64 machine stack bound is {peak} bytes, {expected}"
    if failure.returncode != 1 or b"E136" not in failure.stderr or expected.encode() not in failure.stderr:
        raise AssertionError(failure)


def check(compiler, qemu, work, profile, source, inputs):
    bare, cmd, image, receipt, raw, ordinary, samples = observe(compiler, qemu, work, profile, source, inputs)
    if work.name in ("dispatch", "leaf-match"):
        if struct.pack("<I", 0xd61f0220) not in raw:
            raise AssertionError("the fixture must reach the guarded jump table")
    if work.name == "dispatch":
        ordinary_arm, deeper_arm, fallback = samples
        if deeper_arm <= max(ordinary_arm, fallback):
            raise AssertionError(f"jump table fixture did not reach a deeper frame: {samples}")
    peak = max(samples)
    if peak <= 0:
        raise AssertionError(samples)
    # A receipt plus a stack limit also opts into verification without --verify-output.
    subprocess.run([*bare, "--stack-limit", str(peak)], check=True, timeout=60)
    capped = read_receipt(image, receipt, profile, peak)
    expected = {
        **ordinary,
        "machine_stack_limit_bytes": peak,
        "machine_stack_peak_bytes": peak,
        "machine_stack_exception_frames_excluded": True,
    }
    if image.read_bytes() != raw or capped != expected:
        raise AssertionError(f"unexpected exact-limit build: {capped}")
    if work.name == "outgoing":
        check_stack_schema(image, capped, peak)
    subprocess.run([*cmd, "--stack-limit", str(peak + 16)], check=True, timeout=60)
    expanded = read_receipt(image, receipt, profile, peak + 16)
    if image.read_bytes() != raw or expanded != {**expected, "machine_stack_limit_bytes": peak + 16}:
        raise AssertionError(f"unexpected expanded-limit build: {expanded}")
    before = receipt.read_bytes()
    check_rejection(cmd, peak, work.name)
    if (image.read_bytes(), receipt.read_bytes()) != (raw, before):
        raise AssertionError("stack limit rejection changed existing outputs")
    # The stack limit also verifies an artifact when the caller requests no receipt.
    i = bare.index("--receipt")
    del bare[i:i + 2]
    fresh = work / "fresh.bin"
    bare[bare.index("-o") + 1] = fresh
    check_rejection(bare, peak, work.name)
    if fresh.exists() or receipt.read_bytes() != before:
        raise AssertionError("stack limit rejection created an image or changed the existing receipt")
    subprocess.run([*bare, "--stack-limit", str(peak)], check=True, timeout=60)
    if (fresh.read_bytes(), receipt.read_bytes()) != (raw, before):
        raise AssertionError("the exact-limit build without a receipt changed outputs")
    print(f"PASS AArch64 QEMU {profile} {work.name}: observed {samples}, enforced {peak} bytes", flush=True)
    return peak


def check_inline(compiler, work, profile):
    work.mkdir(parents=True)
    program, image, receipt = (work / name for name in ("input.qq", "payload.bin", "receipt.json"))
    program.write_text("main() uses mmio: asm_u32(0xd2800000)\n")
    cmd = [compiler, "build", "--freestanding", "-t", TARGET, "--verify-output",
           "--receipt", receipt, "-o", image, program]
    cmd.append(f"--{profile}")
    subprocess.run(cmd, check=True, timeout=60)
    raw, report = image.read_bytes(), receipt.read_bytes()
    fail = subprocess.run([*cmd, "--stack-limit", "4096"], capture_output=True, timeout=60)
    if not (fail.returncode == 1 and b"E136" in fail.stderr and b"inline instructions" in fail.stderr):
        raise AssertionError(fail)
    if (image.read_bytes(), receipt.read_bytes()) != (raw, report):
        raise AssertionError("inline stack rejection changed existing outputs")
    print(f"PASS AArch64 {profile} inline word leaves the verified image and receipt untouched", flush=True)
    cmd[cmd.index("--receipt") + 1] = image
    fail = subprocess.run([*cmd, "--stack-limit", "4096"], capture_output=True, timeout=60)
    if not (fail.returncode == 2 and b"artifact and receipt paths must be distinct" in fail.stderr):
        raise AssertionError(fail)
    if (image.read_bytes(), receipt.read_bytes()) != (raw, report):
        raise AssertionError("output-path rejection changed existing outputs")


def cases():
    a = 0x7D7F
    mixed = ((a ^ 1) + (2 ^ 3) + (4 ^ 5) + (6 ^ 7)) * ((8 ^ 9) + (10 ^ 11))
    return (
        ("outgoing", ARGS, [(n, (b"R", expected_call(n))) for n in (40, 125)]),
        ("initializer", INIT, [(None, (b"R", a + mixed))]),
        ("bounds", BOUNDS, [(599, (b"R", 106)), (600, (b"T", 5))]),
        ("dispatch", DISPATCH, [(0, (b"R", 14)), (5, (b"R", 42)), (8, (b"R", 73))]),
        ("leaf-match", LEAF_MATCH, [(0, (b"R", 28)), (3, (b"R", 33)), (5, (b"R", 65)), (8, (b"R", 1))]),
        ("barrier", BARRIER, [(None, (b"R", 17))]),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    qemu = shutil.which("qemu-system-aarch64")
    if not qemu or not shutil.which("clang") or not shutil.which("ld.lld"):
        if args.require_emu:
            parser.error("qemu-system-aarch64, clang and ld.lld are required")
        print("SKIP AArch64 raw stack budget (QEMU or Clang/LLD unavailable)")
        return
    with tempfile.TemporaryDirectory(prefix="qq-a64-stack-") as tmp:
        root = Path(tmp).resolve()
        for profile in ("debug", "release"):
            for name, source, inputs in cases():
                check(args.qq.resolve(), qemu, root / profile / name, profile, source, inputs)
            inputs = [(WIDE_BYTES - 1, (b"R", 77)), (WIDE_BYTES, (b"T", 5))]
            wide = check(args.qq.resolve(), qemu, root / profile / "wide-frame", profile, WIDE_FRAME, inputs)
            if wide < WIDE_BYTES:
                raise AssertionError(f"wide frame reported only {wide} bytes")
            check_inline(args.qq.resolve(), root / profile / "inline", profile)


if __name__ == "__main__":
    main()
