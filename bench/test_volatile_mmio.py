#!/usr/bin/env python3
"""Check volatile accesses against QEMU UART transactions as well as serial output.

Requires Clang, LLD and qemu-system-arm, qemu-system-aarch64 and qemu-system-riscv32
with memory_region_ops tracing. The direct raw images use qq --verify-output.
"""

import argparse
import json
from pathlib import Path
import re
import struct
import subprocess
import tempfile
from typing import NamedTuple

from test_thumbv7em import BUILD, ROOT, START, build_raw, build_thumb, run
from thumb_fault_trace import handler_pc, wait_for_fault

CI_SUITE = "both"


class Board(NamedTuple):
    target: str
    machine: tuple[str, ...]
    tx: int
    control: int
    enable: int
    finish: str


M4 = Board("thumbv7em", ("qemu-system-arm", "-M", "mps2-an386"), 0x40004000, 0x40004008, 3,
           " volatile_store(0xe000ed0c as *word,0x05fa0004)\n")
RV = Board("riscv32-raw", ("qemu-system-riscv32", "-M", "virt", "-bios", "none"), 0x10000000, 0x10000003, 3,
           " volatile_store(0x100000 as *word,0x5555)\n")
A64 = Board("aarch64-raw", ("qemu-system-aarch64", "-M", "virt,gic-version=3", "-cpu", "cortex-a53"),
            0x9000000, 0x9000030, 0x301, "")

# With interrupts disabled, GICD_IROUTER32 can retain affinity bits in both halves.
ROUTER = 0x8006100
ROUTE = 0x100000001

# Set up RAM stack and FP/SIMD, then request PSCI SYSTEM_OFF on return.
# Only the included raw bytes are covered by the compiler receipt.
ENTRY = """\
mov x0,#0x40100000
mov sp,x0
mov x0,#0x300000
msr cpacr_el1,x0
adr x0,vectors
msr vbar_el1,x0
isb
bl code
finish:
mov x0,#0x84000000
add x0,x0,#8
hvc #0
wfi
.balign 2048
vectors:
.rept 16
b finish
.balign 128
.endr
code:
.incbin "raw.bin"
"""

RV_FAULT_ENTRY = """\
.option norvc
la t0,finish
csrw mtvec,t0
call code
.balign 4
finish:
li t0,0x100000
li t1,0x5555
sw t1,0(t0)
wfi
.balign 16
code:
.incbin "raw.bin"
"""

THUMB_FAULT_ENTRY = START.replace(" wfi\n b fault", """\
 movw r0,#0xed0c
 movt r0,#0xe000
 movw r1,#4
 movt r1,#0x05fa
 str r1,[r0]
 b fault""")

ACCESS = re.compile(r"memory_region_ops_(read|write).*? addr (0x[\da-f]+) value (0x[\da-f]+) size (\d+)")
EXECUTED_PC = re.compile(r"^Trace \d+: [^\[]+\[[\da-f]+/([\da-f]+)/")
THUMB_DSB_SY = bytes.fromhex("bff34f8f")


def signed_register(board: Board, width: int):
    # Use the CMSDK baud divisor before setup, NS16550A scratch register or GICD_IPRIORITYR8.
    if board == M4:
        return board.tx + 16, min(width, 2), -17
    if board == RV:
        return board.tx + 7, 1, -17
    return 0x8000420, 4, -2139062144  # Four priority bytes of 0x80.


def program(board: Board, width: int, control: str):
    ty = {1: "byte", 2: "half", 4: "word"}[width]
    reg, size, value = signed_register(board, width)
    prelude = f""" volatile_store({reg:#x} as *i{8 * size},{value})
 signed=volatile_load({reg:#x} as const *i{8 * size}) as int
"""
    valid = f"signed=={value}"
    if board == M4:
        prelude += " volatile_store(0x40004010 as *word,16)\n"
    if board == A64:
        prelude += f""" volatile_store({ROUTER:#x} as *uint,{ROUTE:#x})
 volatile_store({ROUTER:#x} as *uint,{ROUTE:#x})
 route=volatile_load({ROUTER:#x} as const *uint)
 again=volatile_load({ROUTER:#x} as const *uint)
 volatile_store({ROUTER:#x} as *uint,0)
"""
        valid += f"&&route=={ROUTE:#x}&&again==route"
    load = f"_read(CTRL as const *{ty})"
    put = f" _write(TX as *{ty},'Q')\n"
    # Reuse a read (silent on stdout), drop a write or evaluate a store operand twice.
    # In the normal program the two addresses and one value append digits 1, 1, 2.
    second = "first" if control == "merge" else load
    sends = put if control == "drop" else put + put
    extra = " _=_value(&n)\n" if control == "repeat" else ""
    return f"""const TX={board.tx:#x}
const CTRL={board.control:#x}
const ENABLE={board.enable}

_read(p const *{ty}) {ty} uses mem mmio: volatile_load(p)
_write(p *{ty}, v {ty}) uses mem mmio: volatile_store(p,v)

_address(n *word,addr uint) *{ty} uses mem:
 *n=*n*10+1
 addr as *{ty}

_value(n *word) {ty}:
 *n=*n*10+2
 '!'

main() word uses mem mmio:
{prelude} volatile_store(CTRL as *{ty},ENABLE)
 _={load}
 first={load}
 second={second}
 failed=first!=ENABLE && {load}==0
{sends} n word=0
 third=volatile_load(_address(&n,CTRL))
 volatile_store(_address(&n,TX),_value(&n))
{extra} ready=!failed&&first==ENABLE&&second==ENABLE&&third==ENABLE
 good=n==112&&ready&&{valid}
 volatile_store(TX as *{ty},if good: '+' else: '?')
{board.finish} 0
"""


def build(tmp: Path, compiler: Path, board: Board, flags, *, fault=False, verified_thumb=False):
    if verified_thumb:
        if board != M4:
            raise ValueError("Thumb verification requires the Cortex-M4 board")
        raw = build_raw(tmp, compiler, "thumbv7em-raw", flags)
        receipt = json.loads((tmp / "receipt.json").read_text())
        limit = int(flags[flags.index("--stack-limit") + 1])
        if (receipt["verified_indirect_calls"] != 0 or receipt["machine_stack_limit_bytes"] != limit
                or not 0 <= receipt["machine_stack_peak_bytes"] <= limit):
            raise AssertionError(receipt)
        (tmp / "image.bin").write_bytes(raw)
        return
    if board == M4:
        build_thumb(tmp, compiler, flags, start=THUMB_FAULT_ENTRY if fault else START)
        return
    raw = build_raw(tmp, compiler, board.target, flags)
    if board == A64 or fault:
        (tmp / "entry.S").write_text(ENTRY if board == A64 else RV_FAULT_ENTRY)
        target = ["--target=aarch64-none-elf"] if board == A64 else ["--target=riscv32-none-elf", "-march=rv32im_zicsr"]
        run(tmp, "clang", *target, "-nostdlib", "-fuse-ld=lld",
            "-Wl,--oformat=binary,-Ttext=0", "entry.S", "-o", "image.bin")
        if not (tmp / "image.bin").read_bytes().endswith(raw):
            raise AssertionError("boot image changed the verified raw bytes")
    else:
        (tmp / "image.bin").write_bytes(raw)


def device_register(board: Board, addr: int):
    return board.tx <= addr < board.tx + 0x1000 or (board == A64 and 0x8000000 <= addr < 0x8010000)


def boot_with_trace(tmp: Path, board: Board, *, expect_halt=False):
    steps = ["-singlestep", "-d", "int,exec,nochain"] if board == M4 else ["-d", "int"]
    command = [*board.machine, "-display", "none", "-monitor", "none", "-serial", "stdio", "-nic", "none",
               "-no-reboot", "-kernel", "image.bin", *steps, "-trace", "enable=memory_region_ops_read",
               "-trace", "enable=memory_region_ops_write", "-D", "trace"]
    trace_path = tmp / "trace"
    if expect_halt:
        handler = handler_pc((tmp / "image.bin").read_bytes())
        result = wait_for_fault(tmp, command, trace_path, handler)
    else:
        result = subprocess.run(command, cwd=tmp, stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
    trace = trace_path.read_text()
    events = [(op, int(addr, 16), int(value, 16), int(size)) for op, addr, value, size in ACCESS.findall(trace)
              if device_register(board, int(addr, 16))]
    return result, trace, events


def check_thumb_barriers(image: bytes, trace: str, count: int):
    # C11 can share a static barrier between control-flow paths. Check the executed sequence.
    barriers, accesses = 0, 0
    for line in trace.splitlines():
        if step := EXECUTED_PC.match(line):
            pc = int(step[1], 16)
            barriers += image[pc:pc + 4] == THUMB_DSB_SY
        elif (access := ACCESS.search(line)) and device_register(M4, int(access[2], 16)):
            if barriers < (2 if accesses else 1):
                raise AssertionError(f"Missing DSB around MMIO access: {line}")
            barriers = 0
            accesses += 1
    if accesses != count or count <= 0 or not barriers:
        raise AssertionError(f"Expected {count} MMIO accesses, saw {accesses} with {barriers} trailing DSBs")


def check_raw_barriers(tmp: Path, board: Board):
    code_len = json.loads((tmp / "receipt.json").read_text())["verified_instructions"] * 4
    code = (tmp / "raw.bin").read_bytes()[:code_len]
    words = [word for word, in struct.iter_unpack("<I", code)]
    fence = 0xd5033f9f if board == A64 else 0x0ff0000f
    barriers = [i for i, word in enumerate(words) if word == fence]
    if len(barriers) < 4 or len(barriers) % 2:
        raise AssertionError(f"{tmp}: expected at least two barrier pairs, found {barriers}")
    for pre, post in zip(barriers[::2], barriers[1::2]):
        if post != pre + 2:
            raise AssertionError(f"{tmp}: barriers at {pre} and {post} do not surround one instruction")
        word = words[pre + 1]
        if board == A64:
            access = (word & 0x3b000000) == 0x39000000
        else:
            access = (word & 0x7f) in (0x03, 0x23)
        if not access:
            raise AssertionError(f"{tmp}: expected a memory access between barriers, found {word:#010x}")


def check(tmp: Path, board: Board, width: int, control: str):
    result, trace, events = boot_with_trace(tmp, board)
    # UART control and data are separate registers. Readbacks include the discarded load.
    read = ("read", board.control, board.enable, width)
    prefix = b"Q" if control == "drop" else b"QQ"
    suffix = b"!?" if control == "repeat" else b"!+"
    reg, size, value = signed_register(board, width)
    want = [(op, reg, value % (1 << (8 * size)), size) for op in ("write", "read")]
    if board == M4:
        want.append(("write", board.tx + 16, 16, 4))
    if board == A64:
        want.extend((op, ROUTER, ROUTE, 8) for op in ("write", "write", "read", "read"))
        want.append(("write", ROUTER, 0, 8))
    want.append(("write", board.control, board.enable, width))
    want.extend([read] * (2 if control == "merge" else 3))
    want.extend(("write", board.tx, b, width) for b in prefix)
    want.append(read)
    want.extend(("write", board.tx, b, width) for b in suffix)
    if result.returncode or result.stdout != prefix + suffix or events != want:
        raise AssertionError(f"{tmp.name}: {result}\nexpected {want}\nreceived {events}")
    if board == M4:
        check_thumb_barriers((tmp / "image.bin").read_bytes(), trace, len(events))


def reject_build(tmp: Path, compiler: Path, target: str, flags, source: str, reason: str, *, verify=True):
    src = tmp / "reject.qq"
    src.write_text(source)
    paths = [tmp / "reject.bin", tmp / "reject.json"]
    sentinel = b"prior artifact\n"
    for existing in (False, True):
        if existing:
            for path in paths:
                path.write_bytes(sentinel)
        verify_flags = ("--verify-output",) if verify else ()
        run(tmp, compiler, *flags, "-t", target, *verify_flags, "--receipt", paths[1].name,
            src.name, "-o", paths[0].name, reject=reason)
        expected = sentinel if existing else None
        for path in paths:
            if (path.read_bytes() if path.exists() else None) != expected:
                raise AssertionError(f"Rejected build changed {path}")
    for path in paths:
        path.unlink()


def reject_unsupported(tmp: Path, compiler: Path):
    for type_, targets, reason in (
        ("uint", (RV.target,), "riscv32-raw requires an 8, 16 or 32-bit volatile register"),
        ("word", ("x86_64-linux", "riscv64-linux", "wasm32"), "unsupported builtin"),
    ):
        for target in targets:
            for name, expr in (("volatile_load", f"_=volatile_load(0x10000000 as const *{type_})"),
                               ("volatile_store", f"volatile_store(0x10000000 as *{type_},1)")):
                for mode in ((), ("--release",)):
                    reject_build(tmp, compiler, target, ("build", *mode), f"main() uses mem mmio:\n {expr}\n",
                                 f"{reason} {name}" if reason == "unsupported builtin" else reason)


def reject_wide_thumb(tmp: Path, compiler: Path):
    reason = "thumbv7em-raw requires an 8, 16 or 32-bit volatile register"
    for ty in ("int", "uint"):
        for expr in (f"_=volatile_load(0x40004008 as const *{ty})",
                     f"volatile_store(0x40004008 as *{ty},1)"):
            for mode in ("--debug", "--release"):
                for verify in (False, True):
                    reject_build(tmp, compiler, "thumbv7em-raw", ("build", "--freestanding", mode),
                                 f"main() uses mem mmio:\n {expr}\n", reason, verify=verify)


def reject_access(root: Path, compiler: Path, board: Board, width: int, misaligned: bool, *,
                  verified_thumb=False):
    if verified_thumb and width == 8:
        if board != M4:
            raise ValueError("Thumb verification requires the Cortex-M4 board")
        root.mkdir(parents=True, exist_ok=True)
        reject_wide_thumb(root, compiler)
        print("PASS Cortex-M4 rejects 64-bit volatile accesses during build")
        return
    for mode in ("default", "release"):
        for op in ("load", "store"):
            tmp = root / f"{board.target}-{width}-{mode}-{op}"
            tmp.mkdir(parents=True)
            flags = tuple(f for f in BUILD if f != "--release" or mode == "release")
            if verified_thumb and mode == "default":
                flags += ("--debug",)
            t = {2: "half", 4: "word", 8: "uint"}[width]
            # A local shadows this constant in _ptr. The frontend must leave the check to codegen.
            addr = board.tx + int(misaligned)
            expr = f"_=volatile_load(_ptr({addr:#x}))" if op == "load" else f"volatile_store(_ptr({addr:#x}),1)"
            (tmp / "main.qq").write_text(f"""const addr={addr:#x}
_ptr(addr uint) *{t} uses mem: addr as *{t}
main() uses mem mmio:
 {expr}
""")
            build(tmp, compiler, board, flags, fault=True, verified_thumb=verified_thumb)
            result, trace, events = boot_with_trace(tmp, board, expect_halt=verified_thumb)
            trap = "Undefined Instruction" if board == M4 else "breakpoint" if board == RV else "Breakpoint"
            exited = not verified_thumb and result.returncode != 0
            if exited or result.stdout or events or trap not in trace:
                raise AssertionError(f"{tmp}: {result} {events}\n{trace[-2000:]}")


def suite(root: Path, compiler: Path, board: Board, width: int, *, verified_thumb=False):
    target = "thumbv7em-raw" if verified_thumb else board.target
    for mode in ("default", "release", "merge", "drop", "repeat"):
        tmp = root / f"{compiler.name}-{target}-{width}-{mode}"
        tmp.mkdir(parents=True)
        (tmp / "main.qq").write_text(program(board, width, mode))
        flags = [f for f in BUILD if f != "--release" or mode != "default"]
        if verified_thumb and mode == "default":
            flags.append("--debug")
        build(tmp, compiler, board, flags, verified_thumb=verified_thumb)
        check(tmp, board, width, mode)
        if board != M4:
            check_raw_barriers(tmp, board)
    extra = ", 64-bit GIC" if board == A64 else ", 64-bit rejected" if board == RV else ""
    profile = "debug" if verified_thumb else "default"
    print(f"PASS {compiler.name} {target} {8 * width}-bit UART{extra}, {profile}, release and three controls")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, help="also check the Stage 0 C11 emitter")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-mmio-") as directory:
        root = Path(directory)
        for width in (1, 2, 4):
            suite(root / "selfhost", args.qq.resolve(), M4, width)
            if args.qqc:
                suite(root / "stage0", args.qqc.resolve(), M4, width)
        suite(root / "selfhost", args.qq.resolve(), RV, 1)
        suite(root / "selfhost", args.qq.resolve(), A64, 4)
        for compiler in (args.qq, args.qqc):
            if compiler:
                for width in (2, 4, 8):
                    reject_access(root / compiler.name, compiler.resolve(), M4, width, width != 8)
        for board, widths in ((RV, (2, 4)), (A64, (2, 4, 8))):
            for width in widths:
                reject_access(root / "selfhost", args.qq.resolve(), board, width, True)
        reject_unsupported(root, args.qq.resolve())
        print("PASS dynamic alignment traps, wide Cortex-M4 traps, and unsupported builds")
