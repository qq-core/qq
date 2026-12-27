#!/usr/bin/env python3
"""Check RV32 raw results at reset and at a normal call boundary."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
LOAD = 0x80000000
CALLEE = LOAD + 0x1000
INPUT = 0x80401000
WFI = 0x10500073
EBREAK = 0x00100073
OVERFLOW = 0x995CA76B  # FNV-1a tag for overflow
MAX = 0xFFFFFFFFFFFFFFFF

CHECKED_ADD = """\
_checked_add(a,b uint) uint!overflow:
 sum=a+b
 if sum<a: fail overflow
 sum
"""

PROGRAM = f"""const INPUT = {INPUT:#x}

{CHECKED_ADD}
main() uint!overflow uses mem:
 a=load(INPUT as const *uint)
 if a==0:
  result=_checked_add({MAX:#x},1) !overflow: return 7
  return result
 _checked_add(a,1)?
"""


STARTUP = """\
_wrap(n uint) uint!other:
 if n==1: fail other
 n

mut result=_wrap(_checked_add({value:#x},1)?) catch {{_: 7}}

main() uint uses state: result
"""


def observe(emulator, image, work, value, called):
    base = CALLEE if called else LOAD
    raw = image.read_bytes()
    sites = {base + off: insn for off in range(0, len(raw) - 3, 4)
             if (insn := struct.unpack_from("<I", raw, off)[0]) in (WFI, EBREAK)}
    data = work / "input.bin"
    data.write_bytes(struct.pack("<Q", value))
    args = ["-device", f"loader,file={data},addr={INPUT:#x},force-raw=on"]
    kernel = image
    if called:
        # Set sp, call the verified image, then wait with its result registers intact.
        kernel = work / "caller.bin"
        kernel.write_bytes(struct.pack("<5I", 0x80100137, 0x800012B7, 0x000280E7, WFI, 0xFFDFF06F))
        sites[LOAD + 12] = WFI
        args += ["-device", f"loader,file={image},addr={CALLEE:#x},force-raw=on"]
    trace = work / "boot.trace"
    trace.unlink(missing_ok=True)
    cmd = [emulator, "-M", "virt", "-bios", "none", "-display", "none", "-monitor", "none", "-serial", "none",
           "-kernel", kernel, *args, "-singlestep", "-d", "in_asm,cpu",
           "-dfilter", ",".join(f"{pc:#x}+4" for pc in sites), "-D", trace]
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as qemu:
        deadline = time.monotonic() + 10
        try:
            while time.monotonic() < deadline:
                if qemu.poll() is not None:
                    _, stderr = qemu.communicate()
                    raise AssertionError(f"QEMU exited with {qemu.returncode} before the register trace: {stderr!r}")
                if trace.is_file():
                    state = trace.read_text()
                    if re.search(r"\bx\s*31/t6\s+[0-9a-f]+", state):
                        break
                time.sleep(0.025)
            else:
                raise TimeoutError("QEMU produced no complete terminal register trace in 10 seconds")
        finally:
            qemu.kill()
    pc = re.search(r"^\s*pc\s+([0-9a-f]+)", state, re.M)
    assert pc, state
    address = int(pc[1], 16)
    regs = {}
    for reg in ("a0", "a1", "a2", "sp", "ra"):
        match = re.search(rf"\bx\s*\d+/{reg}\s+([0-9a-f]+)", state)
        assert match, state
        regs[reg] = int(match[1], 16)
    return address, sites[address], regs


def check_initializer(compiler, emulator, work, profile):
    source, image = work / "initializer.qq", work / "initializer.bin"
    plain = work / "initializer-plain.bin"
    build = [compiler, "build", f"--{profile}", "--freestanding", "-t", "riscv32-raw", source]
    for value, expected in ((41, (WFI, 42)), (0, (WFI, 7)), (MAX, (EBREAK, 0x11))):
        source.write_text(CHECKED_ADD + "\n" + STARTUP.format(value=value))
        subprocess.run([*build, "--verify-output", "-o", image], check=True, timeout=30)
        subprocess.run([*build, "-o", plain], check=True, timeout=30)
        assert plain.read_bytes() == image.read_bytes()
        if emulator:
            _, op, regs = observe(emulator, image, work, 0, False)
            assert (op, regs["a0"]) == expected, (hex(value), hex(op), regs)
            if value == MAX:
                assert regs["a2"] == OVERFLOW, regs
    if emulator:
        print(f"PASS {profile} QEMU initializer success, caught outer error and argument overflow trap 0x11")


def check(compiler, emulator, work):
    source, image, receipt = work / "checked.qq", work / "image.bin", work / "image.json"
    source.write_text(PROGRAM)
    verified = [compiler, "build", "--freestanding", "--verify-output", "--receipt", receipt,
                "-t", "riscv32-raw", "-o", image, source]
    for profile in ("debug", "release"):
        cmd = [*verified, f"--{profile}"]
        subprocess.run([*cmd, "--stack-limit", "4096"], check=True, timeout=30)
        raw, report_data = image.read_bytes(), receipt.read_bytes()
        report = json.loads(report_data)
        assert report["backend_verified"] and report["target"] == "riscv32-raw"
        assert report["release"] == (profile == "release")
        assert report["artifact_bytes"] == len(raw) and report["artifact_sha256"] == hashlib.sha256(raw).hexdigest()
        assert report["reachable_extern_count"] == report["verified_syscalls"] == report["verified_indirect_calls"] == 0
        check_initializer(compiler, emulator, work, profile)
        if emulator:
            for value, expected in ((41, 42), (0, 7)):
                _, opcode, regs = observe(emulator, image, work, value, False)
                assert (opcode, regs["a0"], regs["a1"], regs["a2"]) == (WFI, expected, 0, 0), regs
            _, opcode, regs = observe(emulator, image, work, MAX, False)
            assert (opcode, regs["a0"], regs["a2"]) == (EBREAK, 0x11, OVERFLOW), (hex(opcode), regs)
            address, opcode, regs = observe(emulator, image, work, MAX, True)
            assert (address, opcode, regs["a2"], regs["sp"], regs["ra"]) == (
                LOAD + 12, WFI, OVERFLOW, 0x80100000, LOAD + 12), regs
            print(f"PASS {profile} QEMU reset success, caught overflow, trap 0x11 and caller error return")
        assert struct.pack("<2I", 0x01100513, EBREAK) in raw, "missing trap 0x11"
        rejected = subprocess.run([*cmd, "--stack-limit", "1"], capture_output=True, timeout=30)
        assert rejected.returncode == 1 and b"error[E136]" in rejected.stderr, rejected
        assert (image.read_bytes(), receipt.read_bytes()) == (raw, report_data)
        print(f"PASS {profile} verified {len(raw)} bytes and preserved outputs on stack rejection")


def raw_emulator(parser, required):
    emulator = shutil.which("qemu-system-riscv32")
    if not emulator:
        if required:
            parser.error("qemu-system-riscv32 is required")
        print("SKIP RV32 QEMU boot, qemu-system-riscv32 unavailable")
    return emulator


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        parser.error("RV32 raw entry checks require Python assertions")
    emulator = raw_emulator(parser, args.require_emu)
    os.environ["QQ_STD"] = str(ROOT / "std")
    with tempfile.TemporaryDirectory(prefix="qq-rv32-raw-entry-") as work:
        check(args.qq.resolve(), emulator, Path(work).resolve())


if __name__ == "__main__":
    main()
