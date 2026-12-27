#!/usr/bin/env python3
"""Verify and run typed native and Wasm MIR calls and complete Wasm programs."""
import argparse
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile

from direct_host import direct_runner
from mir_programs import build_driver, exercise, programs
from test_shared_mir import DATA, MASK, ROOT, SOURCE, expected, run
from test_verify_programs import source_facts, verify as verify_program
from verify_output import PROBE_QQ, parse_elf64_text, text_entry_word
from wasm_wasi import imports, leb, name, sections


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


def leaves(exe):
    data = exe.read_bytes()
    off, _ = parse_elf64_text(data)
    return data[off + 4:off + 4 * text_entry_word(data)]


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
    code = leaves(checked)
    if not code or code != leaves(exe):
        raise ValueError(f"{target} verified leaves differ from runtime code")
    verify(verifier, target, checked, functions + 2)


def native(tmp, verifier, probe, src, rows, arch, target, budget, caller, flags, runner):
    asm, exe, data = (tmp / name for name in ("typed.s", "typed", "results"))
    records = [f"records+{RECORD.size * i}" for i in range(len(RECORDS))]
    build = ("clang", f"--target={target}-gnu", *flags, "-static", "-nostdlib", "-fuse-ld=lld")
    handler = "b trap_handler" if arch == "a64" else "j trap_handler"
    for regs in (0, 1, 2, budget):
        types, code = emit(probe, src, arch, regs, rows)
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


def quoted(data):
    return '"' + "".join(f"\\{b:02x}" for b in data) + '"'


def wasm(tmp, verifier, probe, src, rows, wasmtime):
    # Misalign the view descriptors and place the last byte at the
    # memory boundary. A missing check must not pass as a runtime trap.
    end = 65536
    views = struct.pack("<QQQQ", end - len(DATA), len(DATA), end, 0)
    host = f"""(module $host
 (memory (export "memory") 1)
 (global $reason (mut i32) (i32.const 0))
 (func (export "trap") (param i32) local.get 0 global.set $reason)
 (func (export "last") (result i32) global.get $reason i32.const 0 global.set $reason)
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
        wast.write_text("\n".join(lines) + "\n")
        run(wasmtime, "wast", wast)
        print(f"{mode} verified {len(types)} leaves and passed {len(rows)} calls with {regs} registers", flush=True)


def function_count(data):
    # Wasm folding can change the function count when a body is replaced.
    # Check each module against its own function section.
    for section, start, _ in sections(data):
        if section == 3:
            return leb(data, start)[0]
    raise ValueError("missing Wasm function section")


# Keep the sign separately. The same i64 bits can print as -1 or 18446744073709551615.
# A real host stops at the trap. Invalidate the reason if guest code prints after the callback returns.
HOST = """(module $host
 (memory 1)
 (global $argc (mut i32) (i32.const 0))
 (global $count (mut i32) (i32.const 0))
 (global $reason (mut i32) (i32.const 0))
 (global $traps (mut i32) (i32.const 0))
 (func (export "reset") (param i32)
  local.get 0 global.set $argc i32.const 0 global.set $count
  i32.const 0 global.set $reason i32.const 0 global.set $traps)
 (func (export "args_len") (result i32) global.get $argc)
 (func (export "trap") (param i32)
  local.get 0 global.set $reason global.get $traps i32.const 1 i32.add global.set $traps)
 (func $print (param i64 i32)
  global.get $traps if i32.const -1 global.set $reason end
  global.get $count i32.const 4 i32.shl local.get 0 i64.store
  global.get $count i32.const 4 i32.shl local.get 1 i32.store offset=8
  global.get $count i32.const 1 i32.add global.set $count)
 (func (export "print_u64") (param i64) local.get 0 i32.const 0 call $print)
 (func (export "print_i64") (param i64) local.get 0 local.get 0 i64.const 0 i64.lt_s call $print)
 (func (export "state") (result i32 i32 i32) global.get $count global.get $reason global.get $traps)
 (func (export "line") (param i32) (result i64 i32)
  local.get 0 i32.const 4 i32.shl i64.load local.get 0 i32.const 4 i32.shl i32.load offset=8))
(register "env" $host)"""


def bindings(data):
    initialize = False
    errors = None
    for section, start, end in sections(data):
        if section == 0:
            key, pos = name(data, start)
            if key == "qq.errors":
                if errors is not None:
                    raise ValueError("duplicate qq.errors section")
                errors = json.loads(data[pos:end])
                if not isinstance(errors, dict):
                    raise ValueError("invalid qq.errors section")
        elif section == 7:
            size, pos = leb(data, start)
            for _ in range(size):
                symbol, pos = name(data, pos)
                initialize |= symbol == "__qq_init"
                _, pos = leb(data, pos + 1)
            assert pos == end
    return initialize, errors or {}


def hosted(path, data, cases, wasmtime):
    initialize, errors = bindings(data)
    lines = [HOST, f"(module definition $code binary {quoted(data)})"]
    for argc, case in enumerate(cases, 1):
        # Traps interrupt stack cleanup. Instantiate fresh for each invocation.
        target = f"$program{argc}"
        lines.append(f'(invoke $host "reset" (i32.const {argc}))')
        lines.append(f"(module instance {target} $code)")
        if initialize:
            lines.append(f'(assert_return (invoke {target} "__qq_init"))')
        tag = trap = 0
        if isinstance(case.error, str):
            tag = {"missing": 0xb6f40207}[case.error]
            if errors.get(str(tag)) != case.error:
                raise ValueError(f"{path} missing error name for {tag:#x}")
        elif case.error is not None:
            trap = case.error
        call = f'(invoke {target} "main")'
        lines.append(f'(assert_trap {call} "unreachable")' if trap else
                     f"(assert_return {call} (i64.const {0 if tag else case.status}))")
        lines.append(f'(assert_return (invoke {target} "qq_last_err") (i32.const {tag}))')
        values = case.output.splitlines()
        lines.append(f'(assert_return (invoke $host "state") (i32.const {len(values)}) '
                     f'(i32.const {trap}) (i32.const {int(bool(trap))}))')
        for i, value in enumerate(values):
            number = int(value)
            lines.append(f'(assert_return (invoke $host "line" (i32.const {i})) '
                         f'(i64.const {number}) (i32.const {int(number < 0)}))')
    wast = path.with_suffix(".wast")
    wast.write_text("\n".join(lines) + "\n")
    run(wasmtime, "wast", wast)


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
        if function_count(ordinary) != proof["verified_functions"]:
            raise ValueError(f"{source} incorrect verified function count")
        required = imports(ordinary, namespace)
        if not wasi and required - {"args_len", "trap", "print_u64", "print_i64"}:
            raise ValueError(f"{source} unexpected env imports {required}")
        for path in paths:
            body = path.read_bytes()
            if len(body) > proof["artifact_bytes"] or imports(body, namespace) != required:
                raise ValueError(f"{source} selected a larger Wasm module or changed its imports")
            verify(verifier, target, path, function_count(body))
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
    args = parser.parse_args()
    if not __debug__:
        parser.error("ELF checks require Python assertions")
    if not args.wasmtime:
        parser.error("Wasmtime is required to run typed Wasm calls")
    if direct_runner("x86_64-linux", ROOT) != ():
        parser.error("the MIR probe requires an x86-64 Linux host")
    with tempfile.TemporaryDirectory(prefix="qq_typed_") as td:
        tmp = Path(td)
        verifier, driver = tmp / "verify", tmp / "check_mir.qq"
        driver.write_text(PROBE_QQ)
        build = (args.qq.resolve(), "build", "--release", "--verify-output", "-t", "x86_64-linux")
        run(*build, "-o", verifier, "selfhost/src/receipt.qq", driver)
        probe, src = tmp / "probe", tmp / "typed.qq"
        src.write_text(SOURCE + EXTRA)
        rows = list(cases())
        run(*build, "-o", probe, "selfhost/mir/mir_abi_probe.qq")
        for arch, target, regs, caller, flags in (
            ("a64", "aarch64-linux", 15, ARM, ()),
            ("rv64", "riscv64-linux", 12, RV, ("-march=rv64im", "-mabi=lp64")),
        ):
            runner = direct_runner(target, ROOT)
            if runner is None:
                parser.error(f"need a runner for {target}")
            native(tmp, verifier, probe, src, rows, arch, target, regs, caller, flags, runner)
        wasm(tmp, verifier, probe, src, rows, args.wasmtime)
        driver = build_driver(args.qq.resolve(), tmp)
        facts = {}
        for mode in ("wasi", "wasm"):
            complete(tmp, args.qq.resolve(), verifier, args.wasmtime, driver, mode, facts)


if __name__ == "__main__":
    main()
