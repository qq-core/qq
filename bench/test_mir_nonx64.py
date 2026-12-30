#!/usr/bin/env python3
"""Verify and run typed native and Wasm MIR calls and complete Wasm programs."""
import argparse
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile

from direct_host import direct_runner
from elf64_text import parse_elf64_text, text_entry_range
from mir_driver import ROOT, build_host_driver, run
from mir_programs import build_driver, exercise, programs
from mir_wasm_exports import check as check_wasm_exports
from test_shared_mir import DATA, MASK, SOURCE, expected
from test_verify_programs import source_facts, verify as verify_program
from verify_output import elf64_test_image
from verify_receipts import PROBE_QQ, check_wasm_counts
from wasm_parity import HOST, HOST_START, hosted, quoted, run_wast
from wasm_sections import imports, receipt_counts


EXTRA = """struct Record: x uint,ok bool,unused,y uint
rotate_fields(r Record,s Record,k uint) uint:
 x=r.x
 y=s.y
 for i..k:
  t=x;x=y;y=t
 if r.ok: x else: y
read_field(r Record,s str,i uint) uint:
 d=if r.ok: r.x else: r.y
 (s[i] as uint)/d
wide(a,b,c,d,e,f,g,h uint,r Record,z uint) uint:
 n=if r.ok: r.x else: r.y
 (a*b+c*d+e*f+g*h+n)^(z<<3)
stack_pair(a,b,c,d,e,f,i,j uint,s const []byte,r Record) uint:
 n=a*b+c*d+e*f
 if r.ok:
  q=n/r.x
  return q^((s[i] as uint)<<8)^(s[j] as uint)
 x=s[i] as uint
 y=s[j] as uint
 (n+(x<<8)+y)/r.y
bit_branches(x,y,z uint) uint:
 m=8
 a=y&m
 q=x>>4
 if (q&m)==0: return a^x
 if (x&0x8000000000000000)!=0: return a+x
 z
pack(a,b,c uint) uint: a|(b<<8)|(c>>12)
"""
RECORDS = ((0xdeadc0de01010202, 1, 0), (0, 0, 0x9000000000000004), (0, 1, 79), (7, 0, 0), (19, 0, 3))
# The bool has nonzero padding. Reading it as a word changes the branch.
RECORD = struct.Struct("<QB7sQQ")
RECORD_DATA = b"".join(RECORD.pack(x, ok, b"\xff" * 7, MASK, y) for x, ok, y in RECORDS)
TRAP = (0, 5, 16)


def cases():
    # Invalid indices into the standalone view table and non-boolean
    # arguments have no counterpart at a typed call site.
    base = 0
    for fid, args, status, value in expected():
        base = max(base, fid + 1)
        if status != 3:
            yield fid, args, TRAP[status], value
    for i, (x, ok, y) in enumerate(RECORDS):
        for j, (_, _, z) in enumerate(RECORDS):
            for k in range(5):
                yield base, (i, j, k), 0, x if ok ^ (k & 1) else z
        d = x if ok else y
        for pos in (0, 1, 2, len(DATA), 1 << 32, MASK):
            trap = 5 if pos >= len(DATA) else 0 if d else 16
            yield base + 1, (i, 0, pos), trap, 0 if trap else DATA[pos] // d
        # Bit 61 wraps out. Bit 47 must survive both the stack load and the shift.
        for tail in (2, (1 << 61) | (1 << 47), MASK):
            args = (*range(1, 9), i, tail)
            yield base + 2, args, 0, ((100 + (x if ok else y)) ^ (tail << 3)) & MASK

        # The stack supplies two different descriptors. Division precedes
        # both loads on the true arm and follows both on the false arm.
        # -43 + 12 + 30 wraps to MASK, so adding a nonzero byte pair wraps again.
        last = len(DATA) - 1
        for view, first, second in (
            (0, 0, 0), (0, 1, last), (0, last, 1), (1, 0, 0),
            (0, len(DATA), 0), (0, 0, len(DATA)), (0, 1 << 32, 1), (0, 1, 1 << 32), (0, MASK, 0), (0, 0, MASK),
        ):
            args = (MASK, 43, 3, 4, 5, 6, first, second, view, i)
            bounds = view == 1 or max(first, second) >= len(DATA)
            if bounds or d == 0:
                trap = 16 if (ok and d == 0) or not bounds else 5
                yield base + 3, args, trap, 0
            else:
                pair = (DATA[first] << 8) | DATA[second]
                yield base + 3, args, 0, (MASK // d) ^ pair if ok else ((MASK + pair) & MASK) // d

    for x in (0, 1, 128, 1 << 63, (1 << 63) | 128, MASK):
        for y in (0, 8):
            a = y & 8
            result = a ^ x if not (x & 128) else a + x if x >> 63 else 19
            yield base + 4, (x, y, 19), 0, result & MASK
    for a, b, c in ((0, 0x7f, 0xff), (MASK, 0, 0), (0x1234, MASK, 1 << 60), (1, 1 << 63, MASK)):
        yield base + 5, (a, b, c), 0, (a | b << 8 | c >> 12) & MASK


def arguments(kinds, args, views, records):
    return [views[x] if k == "v" else records[x] if k == "r" else x for k, x in zip(kinds, args, strict=True)]


def emit(probe, src, arch, regs, rows):
    raw = subprocess.check_output([probe, src, arch, str(regs)], timeout=30)
    header, code = raw.split(b"\n", 1)
    types = header.decode().split(",")
    if {fid for fid, *_ in rows} != set(range(len(types))):
        raise ValueError(f"{arch} function census differs from the oracle")
    return types, code


# Each row holds a function pointer, eight register arguments and two
# stack arguments. Only trap handlers may discard the callee's frame.
# Collect pairs of (result, trap) in order, then write them in one call.
ARM = """
 sub sp,sp,#16
 mov x20,sp
 ldr x19,=rows
 ldr x21,=results
 ldr x22,=end_rows
next:
 ldr x8,[x19]
 ldp x0,x1,[x19,#8]
 ldp x2,x3,[x19,#24]
 ldp x4,x5,[x19,#40]
 ldp x6,x7,[x19,#56]
 ldp x9,x10,[x19,#72]
 stp x9,x10,[sp]
 blr x8
 cmp sp,x20
 b.ne bad
 mov x1,#0
 b save
trap_handler:
 mov sp,x20
 mov x1,x0
 mov x0,#0
save:
 stp x0,x1,[x21],#16
 add x19,x19,#88
 cmp x19,x22
 b.ne next
 mov x0,#1
 ldr x1,=results
 sub x2,x21,x1
 mov x8,#64
 svc #0
 mov x0,#0
 mov x8,#93
 svc #0
bad:
 brk #0
 .ltorg
"""

RV = """
 .option norelax
 addi sp,sp,-16
 mv s1,sp
 la s0,rows
 la s2,results
 la s3,end_rows
next:
 ld t0,0(s0)
 ld a0,8(s0)
 ld a1,16(s0)
 ld a2,24(s0)
 ld a3,32(s0)
 ld a4,40(s0)
 ld a5,48(s0)
 ld a6,56(s0)
 ld a7,64(s0)
 ld t1,72(s0)
 ld t2,80(s0)
 sd t1,0(sp)
 sd t2,8(sp)
 jalr t0
 bne sp,s1,bad
 li a1,0
 j save
trap_handler:
 mv sp,s1
 mv a1,a0
 li a0,0
save:
 sd a0,0(s2)
 sd a1,8(s2)
 addi s2,s2,16
 addi s0,s0,88
 bne s0,s3,next
 li a0,1
 la a1,results
 sub a2,s2,a1
 li a7,64
 ecall
 li a0,0
 li a7,93
 ecall
bad:
 ebreak
"""


def verify(verifier, target, path, functions):
    result = run(verifier, target, path)
    match = re.fullmatch(r"OK fns=(\d+) insns=([1-9]\d*) br=\d+\n", result)
    if not match or int(match[1]) != functions:
        raise ValueError(f"{target} expected {functions} verified functions, got {result!r}")


def assemble(build, asm, exe, trap, body, caller):
    # One trap instruction precedes f0. The ELF entry follows the last leaf.
    asm.write_text("\n".join([".text", f"caught: {trap}", body, ".globl _start", "_start:", *caller, ""]))
    run(*build, asm, "-o", exe)


def verify_leaves(verifier, target, build, asm, exe, body, functions):
    # Runtime calls are indirect and traps resume the next case. Give the
    # verifier direct calls to all leaves and a terminal trap instead.
    call, stop = ("bl", "brk #0") if target == "aarch64-linux" else ("jal ra,", "ebreak")
    roots = [f"{call} f{i}" for i in range(functions)]
    checked = exe.with_name("checked")
    assemble(build, asm, checked, stop, body, [*roots, f"{call} caught", stop])
    linked = checked.read_bytes()
    runtime = exe.read_bytes()
    start, entry = text_entry_range(linked)
    first, end = text_entry_range(runtime)
    if entry <= start + 4 or linked[start + 4:entry] != runtime[first + 4:end]:
        raise ValueError(f"{target} verified leaves differ from runtime code")
    # Keep the linked instructions and entry relative to .text, but use the
    # compiler's static segment layout for the verifier instead of LLD's.
    _, size = parse_elf64_text(linked)
    machine, = struct.unpack_from("<H", linked, 18)
    checked.write_bytes(elf64_test_image(linked[start:start + size], machine, entry_offset=entry - start))
    verify(verifier, target, checked, functions + 2)


def aarch64_words(code, fid):
    leaf = code.split(f"\nf{fid}:\n".encode(), 1)[1].split(b"\nf", 1)[0]
    return [int(w) for line in leaf.splitlines() if line.startswith(b".long ")
            for w in line.removeprefix(b".long ").split(b",")]


def aarch64_bit_branch(word):
    return word & 0x7E000000 == 0x36000000


def check_aarch64_fusions(code, count):
    words = aarch64_words(code, count - 1)
    shifts = [(w >> 22 & 3, w >> 10 & 63) for w in words if w & 0xFF200000 == 0xAA000000]
    if shifts != [(0, 8), (1, 12)]:
        raise ValueError(f"AArch64 pack must use shifted ORR operands, got shifts {shifts}")
    words = aarch64_words(code, count - 2)
    bits = [(w >> 26 & 32) | (w >> 19 & 31) for w in words if aarch64_bit_branch(w)]
    if bits != [3, 63]:
        raise ValueError(f"AArch64 bit branches must test bits 3 and 63, got {bits}")


def aarch64_range_cases(tmp):
    # Each dependent update adds two words. The short case adds one final word.
    parts, rows = [], []
    for fid, updates, extra in ((0, 4094, True), (1, 4095, False)):
        tail = "a+y" if extra else "a"
        parts += [f"bit_range_{fid}(x,y,z uint) uint:\n if (x&1)!=0: return 13\n a=x\n",
                  " a=(a+y)^z\n" * updates, f" {tail}\n"]
        for x, y, z in ((0, 3, 5), (1, 3, 5), (4, 0, 9), (7, 15, 1)):
            value = x
            for _ in range(updates):
                value = ((value + y) & MASK) ^ z
            rows.append((fid, (x, y, z), 0, 13 if x & 1 else (value + extra * y) & MASK))
    src = tmp / "bit_range.qq"
    src.write_text("".join(parts))
    return src, rows


def check_aarch64_bit_range(code):
    short, = aarch64_words(code, 0)[:1]
    if not aarch64_bit_branch(short) or (short >> 5 & 0x3FFF) != 8191:
        raise ValueError(f"AArch64 bit branch at +8191 words has encoding {short:#x}")
    test, branch = aarch64_words(code, 1)[:2]
    if test & 0xFFFFFC1F != 0xF240001F or branch & 0xFF000010 != 0x54000000 or (branch >> 5 & 0x7FFFF) != 8192:
        raise ValueError(f"AArch64 bit branch at +8192 words must use TST and B.cond, got {test:#x}, {branch:#x}")


def native(tmp, verifier, probe, src, rows, arch, target, budget, caller, flags, runner):
    asm, exe, data = (tmp / name for name in ("typed.s", "typed", "results"))
    records = [f"records+{RECORD.size * i}" for i in range(len(RECORDS))]
    build = ("clang", f"--target={target}-gnu", *flags, "-static", "-nostdlib", "-fuse-ld=lld")
    handler = "b trap_handler" if arch == "a64" else "j trap_handler"
    batches = [(src, rows, regs) for regs in (0, 1, 2, budget)]
    if arch == "a64":
        range_src, range_rows = aarch64_range_cases(tmp)
        batches.append((range_src, range_rows, budget))
    for source, rows, regs in batches:
        types, code = emit(probe, source, arch, regs, rows)
        if source != src:
            check_aarch64_bit_range(code)
        elif arch == "a64" and regs == budget:
            check_aarch64_fusions(code, len(types))
        body = code.decode()
        lines = [caller,
                 f".bss\n.balign 8\nresults: .skip {16 * len(rows)}",
                 ".section .rodata\n.balign 8\nrows:"]
        for fid, args, *_ in rows:
            values = arguments(types[fid], args, ("views", "views+16"), records)
            if len(values) > 10:
                raise ValueError(f"too many arguments for f{fid}")
            values.extend([0] * (10 - len(values)))
            lines.append(f".quad f{fid}," + ",".join(map(str, values)))
        lines += ["end_rows:", f"views: .quad bytes,{len(DATA)},0,0",
                  "records: .byte " + ",".join(map(str, RECORD_DATA)),
                  "bytes: .byte " + ",".join(map(str, DATA))]
        assemble(build, asm, exe, handler, body, lines)
        verify_leaves(verifier, target, build, asm, exe, body, len(types))
        with data.open("wb") as out:
            subprocess.run([*runner, exe], check=True, timeout=30, stdout=out)
        for row, pair in zip(rows, struct.iter_unpack("<QQ", data.read_bytes()), strict=True):
            fid, args, trap, value = row
            if pair != (value, trap):
                raise ValueError(f"{arch} regs={regs} f{fid}{args} expected {(value, trap)}, got {pair}")
        print(f"{arch} verified {len(types)} leaves and passed {len(rows)} calls with {regs} registers", flush=True)


def check_wast_counts(tmp, wasmtime):
    guest = '(module $guest (func (export "value") (result i32) i32.const 7) (func (export "stop") unreachable))'
    success = '(assert_return (invoke $guest "value") (i32.const 7))'
    trapped = '(assert_trap (invoke $guest "stop") "unreachable")'
    observed = '(assert_return (invoke $host "state") (i32.const 0) (i32.const 0) (i32.const 0))'
    prefix = (HOST, guest)
    checks = (success, observed, trapped, observed)
    run_wast(wasmtime, tmp / "observed.wast", prefix + checks, 2)
    for name, runner, body, message in (
        ("silent", "true", checks, "expected 2 completed Wasm checks"),
        ("missing-call", wasmtime, checks[1:], "expected 2 guest assertions, got 1"),
        ("extra-call", wasmtime, checks + (success,), "expected 2 guest assertions, got 3"),
        ("missing-observation", wasmtime, checks[:-1], "expected 2 completed Wasm checks"),
        ("extra-observation", wasmtime, checks + (observed,), "expected 2 completed Wasm checks"),
    ):
        try:
            run_wast(runner, tmp / f"{name}.wast", prefix + body, 2)
        except ValueError as error:
            if message not in str(error):
                raise
        else:
            raise ValueError(f"Wasm runner accepted the {name} control")
    print("Wasm checked two calls and rejected five incomplete or duplicated checks", flush=True)


def wasm(tmp, verifier, probe, src, rows, wasmtime):
    # Misalign the view descriptors and place the last byte at the
    # memory boundary. A missing check must not pass as a runtime trap.
    end = 65536
    views = struct.pack("<QQQQ", end - len(DATA), len(DATA), end, 0)
    host = HOST_START + f"""
 (memory (export "memory") 1)
 (global $reason (mut i32) (i32.const 0))
 (func (export "trap") (param i32) local.get 0 global.set $reason)
 (func (export "last") (result i32) call $observe global.get $reason i32.const 0 global.set $reason)
 (data (i32.const 65) {quoted(views)})
 (data (i32.const 128) {quoted(RECORD_DATA)})
 (data (i32.const {end - len(DATA)}) {quoted(DATA)}))
(register "host" $host)"""
    records = [128 + RECORD.size * i for i in range(len(RECORDS))]
    for regs, mode in ((0, "wasm"), (1, "wasm"), (2, "wasm"), (64, "wasm"), (64, "bare")):
        wast = tmp / f"{mode}-{regs}.wast"
        types, code = emit(probe, src, mode, regs, rows)
        module = wast.with_suffix(".wasm")
        module.write_bytes(code)
        verify(verifier, "wasm32", module, len(types))
        lines = [host, f"(module $target binary {quoted(code)})"]
        for fid, args, trap, value in rows:
            values = arguments(types[fid], args, (65, 81), records)
            argv = " ".join(f"(i64.const {x})" for x in values)
            call = f'(invoke $target "f{fid}" {argv})'
            lines.append(f'(assert_trap {call} "unreachable")' if trap else
                         f"(assert_return {call} (i64.const {value}))")
            reason = trap if mode == "wasm" else 0
            lines.append(f'(assert_return (invoke $host "last") (i32.const {reason}))')
        run_wast(wasmtime, wast, lines, len(rows))
        print(f"{mode} verified {len(types)} leaves and passed {len(rows)} calls with {regs} registers", flush=True)


def complete(tmp, qq, verifier, wasmtime, driver, mode, facts):
    wasi = mode == "wasi"
    target = "wasm32-wasi" if wasi else "wasm32"
    namespace = "wasi_snapshot_preview1" if wasi else "env"
    runs = 0
    for source, paths, cases in programs(driver, tmp, mode):
        plain = tmp / "cli.wasm"
        proof, _ = verify_program(qq, source, target, output=plain)
        facts[source] = source_facts(proof, facts.get(source), source, target)
        ordinary = plain.read_bytes()
        if ordinary != paths[0].read_bytes():
            raise ValueError(f"{source} ordinary {target} emission differs from the CLI")
        check_wasm_counts(ordinary, proof)
        required = imports(ordinary, namespace)
        for path in paths:
            body = path.read_bytes()
            if len(body) > proof["artifact_bytes"] or imports(body, namespace) != required:
                raise ValueError(f"{source} selected a larger Wasm module or changed its imports")
            verify(verifier, target, path, receipt_counts(body)[0])
            if wasi:
                exercise([wasmtime, "run", path], cases)
            else:
                hosted(path, body, cases, wasmtime)
            runs += len(cases)
    print(f"{target} verified complete programs and passed {runs} executions with selection and fallback")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--wasmtime", default=shutil.which("wasmtime"))
    parser.add_argument("--native-only", action="store_true", help="run only the AArch64 and RV64 gates")
    args = parser.parse_args()
    if not args.native_only and not args.wasmtime:
        parser.error("Wasmtime is required to run typed Wasm calls")
    if direct_runner("x86_64-linux", ROOT) != ():
        parser.error("the MIR probe requires an x86-64 Linux host")
    with tempfile.TemporaryDirectory(prefix="qq_typed_") as td:
        tmp = Path(td).resolve()
        if not args.native_only:
            check_wast_counts(tmp, args.wasmtime)
        verifier, driver = tmp / "verify", tmp / "check_mir.qq"
        driver.write_text(PROBE_QQ)
        qq = args.qq.resolve()
        build_host_driver(qq, verifier, "selfhost/src/receipt.qq", driver)
        probe, src = tmp / "probe", tmp / "typed.qq"
        src.write_text(SOURCE + EXTRA)
        rows = list(cases())
        build_host_driver(qq, probe, "selfhost/mir/mir_abi_probe.qq")
        for arch, target, regs, caller, flags in (
            ("a64", "aarch64-linux", 15, ARM, ()),
            ("rv64", "riscv64-linux", 12, RV, ("-march=rv64im", "-mabi=lp64")),
        ):
            runner = direct_runner(target, ROOT)
            if runner is None:
                parser.error(f"need a runner for {target}")
            native(tmp, verifier, probe, src, rows, arch, target, regs, caller, flags, runner)
        if args.native_only:
            return
        wasm(tmp, verifier, probe, src, rows, args.wasmtime)
        driver = build_driver(qq, tmp)
        facts = {}
        for mode in ("wasi", "wasm"):
            complete(tmp, qq, verifier, args.wasmtime, driver, mode, facts)
        check_wasm_exports(tmp, qq, driver,
                           lambda target, path, count: verify(verifier, target, path, count), args.wasmtime)


if __name__ == "__main__":
    main()
