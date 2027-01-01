#!/usr/bin/env python3
"""Check RV32 raw results at reset and at a normal call boundary."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import time

from direct_host import unique_fields
from verify_receipts import check_receipt_schema

ROOT = Path(__file__).resolve().parents[1]
TARGET = "riscv32-raw"
LOAD = 0x80000000
CALLEE = LOAD + 0x1000
INPUT = 0x80401000
WFI = 0x10500073
EBREAK = 0x00100073
OVERFLOW = 0x995CA76B  # FNV-1a tag for overflow
MAX = 0xFFFFFFFFFFFFFFFF
WIDTH_PROBE = 1 << 32
WIDTH_EXPECTED = 0x333423432323
CATCH_PROBE = 2 << 32
CATCH_EXPECTED = 0x300000001

CHECKED_ADD = """\
_checked_add(a,b uint) uint!overflow:
 sum=a+b
 if sum<a: fail overflow
 sum
"""

PROGRAM = f"""const INPUT = {INPUT:#x}
const LAST_WORD = {WIDTH_PROBE - 1:#x}

_word_patterns(raw uint) uint:
 u=raw as u32
 s=raw as i32
 a=match u:
  4294967298..=4294967299: 1
  -3..=-1: 2
  LAST_WORD: 4
  0..4294967297: 3
  _: 7
 b=match s:
  2147483648..=2147483650: 0x10
  -1|2147483647: 0x30
  -4294967296..=1: 0x20
  _: 0x40
 a|b

{CHECKED_ADD}
main() uint!overflow uses mem:
 a=load(INPUT as const *uint)
 if a==0:
  result=_checked_add({MAX:#x},1) !overflow: return 7
  return result
 if a>>32==1:
  result=0
  for i,offset in [0,1,2,0x8000_0000,0xffff_ffff,0x7fff_ffff]: result|=_word_patterns(a+offset)<<(8*i)
  return result
 if a>>32==2:
  result=_checked_add(a,{MAX:#x}) !overflow:
   match a:
    {CATCH_PROBE:#x}: {CATCH_EXPECTED:#x}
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
    if pc is None:
        raise AssertionError(f"missing PC in QEMU register trace: {state}")
    address = int(pc[1], 16)
    if address not in sites:
        raise AssertionError(f"unexpected QEMU trace PC {address:#x}: {state}")
    regs = {}
    for reg in ("a0", "a1", "a2", "sp", "ra"):
        match = re.search(rf"\bx\s*\d+/{reg}\s+([0-9a-f]+)", state)
        if match is None:
            raise AssertionError(f"missing {reg} in QEMU register trace: {state}")
        regs[reg] = int(match[1], 16)
    return address, sites[address], regs


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def build_checked(cmd, image, receipt, profile):
    plain = image.with_suffix(".plain.bin")
    subprocess.run([*cmd, "--verify-output", "--receipt", receipt, "-o", image], check=True, timeout=30)
    subprocess.run([*cmd, "-o", plain], check=True, timeout=30)
    raw, report_data = image.read_bytes(), receipt.read_bytes()
    require(plain.read_bytes() == raw, f"{profile}: verification changed {image.name}")
    report = json.loads(report_data, object_pairs_hook=unique_fields)
    check_receipt_schema(report, image, TARGET, True)
    require(report["release"] is (profile == "release"), report)
    require(report["reachable_extern_count"] == report["verified_syscalls"] == report["verified_indirect_calls"] == 0,
            report)
    return raw, report_data


def check_initializer(compiler, emulator, work, profile):
    source, image, receipt = work / "initializer.qq", work / "initializer.bin", work / "initializer.json"
    build = [compiler, "build", f"--{profile}", "--freestanding", "-t", TARGET, source]
    for value, expected in ((41, (WFI, 42)), (0, (WFI, 7)), (MAX, (EBREAK, 0x11))):
        source.write_text(CHECKED_ADD + "\n" + STARTUP.format(value=value))
        build_checked(build, image, receipt, profile)
        if emulator:
            _, op, regs = observe(emulator, image, work, 0, False)
            require((op, regs["a0"]) == expected, (hex(value), hex(op), regs))
            if value == MAX:
                require(regs["a2"] == OVERFLOW, regs)
    if emulator:
        print(f"PASS {profile} QEMU initializer success, caught outer error and argument overflow trap 0x11")


def check_word_points(compiler, work):
    # A point must fit its type. A range can extend past either end.
    source = work / "points.qq"
    source.write_text("""const ABOVE_WORD = 0x1_0000_0000
unsigned(x u32) uint: match x {
 ABOVE_WORD: 1
 4294967297: 2
 -1: 3
 _: 0
}
signed(x i32) uint: match x { -4294967296: 1, _: 0 }
""")
    result = subprocess.run([compiler, "check", "--json", source], capture_output=True, timeout=30)
    require(result.returncode == 1 and not result.stderr, result)
    errors = json.loads(result.stdout)["errors"]
    require([(e["line"], e["code"]) for e in errors] == [(n, "E116") for n in (3, 4, 5, 8)], errors)


def check(compiler, emulator, work):
    check_word_points(compiler, work)
    source, image, receipt = work / "checked.qq", work / "image.bin", work / "image.json"
    source.write_text(PROGRAM)
    build = [compiler, "build", "--freestanding", "-t", TARGET, source]
    for profile in ("debug", "release"):
        cmd = [*build, f"--{profile}"]
        raw, report_data = build_checked([*cmd, "--stack-limit", "4096"], image, receipt, profile)
        check_initializer(compiler, emulator, work, profile)
        if emulator:
            cases = ((41, 42), (0, 7), (WIDTH_PROBE, WIDTH_EXPECTED),
                     (CATCH_PROBE, CATCH_EXPECTED), (CATCH_PROBE + 1, 0))
            for value, expected in cases:
                _, opcode, regs = observe(emulator, image, work, value, False)
                result = regs["a1"] << 32 | regs["a0"]
                require((opcode, result, regs["a2"]) == (WFI, expected, 0),
                        f"{profile} reset input {value}: expected {expected}, got opcode {opcode:#x} and {regs}")
            _, opcode, regs = observe(emulator, image, work, MAX, False)
            require((opcode, regs["a0"], regs["a2"]) == (EBREAK, 0x11, OVERFLOW), (hex(opcode), regs))
            address, opcode, regs = observe(emulator, image, work, MAX, True)
            require((address, opcode, regs["a2"], regs["sp"], regs["ra"]) ==
                    (LOAD + 12, WFI, OVERFLOW, 0x80100000, LOAD + 12), regs)
            print(f"PASS {profile} QEMU integer pattern widths and wide catch results")
            print(f"PASS {profile} QEMU reset success, caught overflow, trap 0x11 and caller error return")
        require(struct.pack("<2I", 0x01100513, EBREAK) in raw, "missing trap 0x11")
        rejected = subprocess.run([*cmd, "--verify-output", "--receipt", receipt, "-o", image, "--stack-limit", "1"],
                                  capture_output=True, timeout=30)
        require(rejected.returncode == 1 and b"error[E136]" in rejected.stderr, rejected)
        require((image.read_bytes(), receipt.read_bytes()) == (raw, report_data),
                f"{profile}: rejected build changed the image or receipt")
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
    emulator = raw_emulator(parser, args.require_emu)
    os.environ["QQ_STD"] = str(ROOT / "std")
    with tempfile.TemporaryDirectory(prefix="qq-rv32-raw-entry-") as work:
        check(args.qq.resolve(), emulator, Path(work).resolve())


if __name__ == "__main__":
    main()
