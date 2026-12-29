#!/usr/bin/env python3
"""Inspect live Linux worker stacks on the host or under QEMU user mode."""

import argparse
import ctypes
import os
from pathlib import Path
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time

if __package__:
    from .direct_host import direct_runner, verified_artifact
else:
    from direct_host import direct_runner, verified_artifact

ROOT = Path(__file__).resolve().parents[1]
KIB = 1024
GUARD = 64 * KIB
STACK = 2048 * KIB
PROGRAM = """import std/sync
import std/signal

_pause(tag str) uses io:
 io.print(tag)
 ack byte[1]
 _=io.read_stdin_bytes(ack[..]) !read { return }

struct Pad: data byte[524288]

_worker(seed uint) uses io sync:
 if signal.take()!=0: return
 // Grow the frame with a late temporary but skip its zero initialization at run time.
 if seed==0: print_u(Pad{}.data[seed] as uint)
 _pause("w")

main() int uses io mem sync alloc:
 t=sync.spawn(_worker,42) !thread { return 1 }
 if t.join()!=0: return 2
 _pause("j")
 0
"""
# The byte passed to read is in the bottom KiB of the live worker frame.
# A worker can already exist when another thread installs process-wide handlers.
SIGNAL_PROGRAM = """import std/signal
import std/io

_install(cb Fn() bool uses io sync) bool uses io sync: cb()

_worker(n uint) uses io:
 ack byte[SIZE]
 _ = io.read_stdin_bytes(ack[..n]) !read { return }

main() int uses io mem sync:
 t = thread_spawn(_worker, 1)
 if t == 0: return 92
 if !_install(|| t!=0&&signal.install()): return 91
 puts("i")
 if thread_join(t) != 0: return 93
 if signal.take() != signal.SIGTERM: return 94
 puts("j")
 ack byte[1]
 _ = io.read_stdin_bytes(ack[..]) !read { return 95 }
 0
""".replace("SIZE", str(STACK - 768))
PROBE_PROGRAM = """struct Pad4064: data byte[4064]
struct Pad4080: data byte[4080]
struct Pad5000: data byte[5000]
struct Pad8128: data byte[8128]

probe_4064(seed uint) uint:
 if seed == 0: return Pad4064{}.data[seed] as uint
 seed

probe_4080(seed uint) uint:
 if seed == 0: return Pad4080{}.data[seed] as uint
 seed

probe_5000(seed uint) uint:
 if seed == 0: return Pad5000{}.data[seed] as uint
 seed

probe_8128(seed uint) uint:
 if seed == 0: return Pad8128{}.data[seed] as uint
 seed

main() int:
 _ = probe_4064(1)
 _ = probe_4080(1)
 _ = probe_5000(1)
 _ = probe_8128(1)
 0
"""
NEAR_GUARD_PROGRAM = """import std/sync

_pause(tag str) uses io:
 io.print(tag)
 ack byte[1]
 _ = io.read_stdin_bytes(ack[..]) !read { return }

// On 4 KiB pages the worker stops a few hundred bytes into page three above the guard.
// Only the probe for the final partial step of Edge reaches page one.
struct Pad: data byte[2088320]
struct Edge: data byte[5000]

_probe_edge(seed uint) uint:
 if seed == 0: return Edge{}.data[seed] as uint
 seed

_worker(seed uint) uses io:
 if seed == 0: print_u(Pad{}.data[seed] as uint)
 v=_probe_edge(seed)
 print_u(v)
 _pause("w")

main() int uses io mem sync alloc:
 t = sync.spawn(_worker,42) !thread { return 1 }
 if t.join() != 0: return 2
 _pause("j")
 0
"""


def mappings(proc):
    for line in (proc / "maps").read_text().splitlines():
        region, perms, *_ = line.split()
        lo, hi = (int(x, 16) for x in region.split("-"))
        yield lo, hi, perms


def guarded_stacks(proc):
    guard_end = None
    for lo, hi, perms in mappings(proc):
        if lo == guard_end and perms == "rw-p" and hi - lo >= STACK:
            yield lo
        guard_end = hi if perms == "---p" and hi - lo >= GUARD else None


def probed(proc, base):
    # Sample the middle of the frame, clear of the TCB, spills and nested calls.
    # Bit 63 indicates a present mapping, including the shared zero page.
    page = os.sysconf("SC_PAGESIZE")
    count = 320 * KIB // page
    try:
        with (proc / "pagemap").open("rb") as f:
            f.seek((base + STACK - 384 * KIB) // page * 8)
            entries = struct.unpack(f"={count}Q", f.read(count * 8))
    except (PermissionError, FileNotFoundError):
        return None
    return sum(e >> 63 for e in entries), count


def wait_for(child, tag):
    if not select.select([child.stdout], [], [], 10)[0] or child.stdout.read(1) != tag:
        raise AssertionError(f"{child.args} did not report {tag}")


def check(cmd):
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as child:
        try:
            proc = Path(f"/proc/{child.pid}")
            wait_for(child, b"w")
            before = list(mappings(proc))
            active = {base: probed(proc, base) for base in guarded_stacks(proc)}
            child.stdin.write(b"1")
            wait_for(child, b"j")
            # Check that both guard and stack were unmapped, even if a larger VMA split.
            after = list(mappings(proc))
            gone = [base for base in active
                    if all(hi <= base - GUARD or lo >= base + STACK for lo, hi, _ in after)]
            if len(gone) != 1:
                raise AssertionError(f"{cmd} expected one guarded stack released on join")
            base = gone[0]
            # A take without a reachable installer needs no alternate stack.
            # Allow an unrelated adjacent mapping to remain across the join.
            end = base + STACK
            if any(lo <= end < hi for lo, hi, _ in before) and not any(lo <= end < hi for lo, hi, _ in after):
                raise AssertionError(f"{cmd} released an unused signal stack")
            pages = active[base]
            if pages is None:
                print("SKIP page presence check, pagemap unavailable")
            elif pages[0] != pages[1]:
                raise AssertionError(f"{cmd} touched {pages[0]} of {pages[1]} interior pages")
            child.stdin.write(b"2")
            if child.wait(timeout=10):
                raise AssertionError(f"{cmd} exited with {child.returncode}")
        finally:
            if child.poll() is None:
                child.kill()


def wait_tag(child, tag):
    seen = bytearray()
    while tag not in bytes(seen):
        if not select.select([child.stdout], [], [], 10)[0]:
            raise AssertionError(f"{child.args} did not report {tag!r}")
        value = child.stdout.read(1)
        if not value:
            raise AssertionError(f"{child.args} exited before {tag!r}")
        seen.extend(value)


def probed_bottom(proc, base):
    page = os.sysconf("SC_PAGESIZE")
    count = 4
    try:
        with (proc / "pagemap").open("rb") as f:
            f.seek(base // page * 8)
            entries = struct.unpack(f"={count}Q", f.read(count * 8))
    except (PermissionError, FileNotFoundError):
        return None
    return sum(e >> 63 for e in entries), count


def check_near_guard(cmd):
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as child:
        try:
            wait_tag(child, b"w")
            proc = Path(f"/proc/{child.pid}")
            active = list(guarded_stacks(proc))
            if len(active) != 1:
                raise AssertionError(f"{cmd} expected one guarded stack")
            pages = probed_bottom(proc, active[0])
            if pages is None:
                print("SKIP bottom-page presence check, pagemap unavailable")
            elif pages[0] != pages[1]:
                raise AssertionError(f"{cmd} touched {pages[0]} of {pages[1]} pages next to the guard")
            child.stdin.write(b"1")
            wait_tag(child, b"j")
            after = list(mappings(proc))
            gone = [base for base in active
                    if all(hi <= base - GUARD or lo >= base + STACK for lo, hi, _ in after)]
            if len(gone) != 1:
                raise AssertionError(f"{cmd} expected the guarded stack released on join")
            child.stdin.write(b"2")
            if child.wait(timeout=10):
                raise AssertionError(f"{cmd} exited with {child.returncode}")
        finally:
            if child.poll() is None:
                child.kill()


def signal_blocked_worker(child, proc):
    # QEMU also starts helper threads. Find the one reading stdin at the edge
    # of the guest's guarded mapping. Linux read is syscall 0 on x64, 63 on A64/RV64.
    stacks = tuple(guarded_stacks(proc))
    deadline = time.monotonic() + 5
    while child.poll() is None and time.monotonic() < deadline:
        for task in (proc / "task").iterdir():
            if task.name == str(child.pid):
                continue
            try:
                call = (task / "syscall").read_text().split()
            except FileNotFoundError:
                continue
            if len(call) < 4 or call[0] not in ("0", "63") or int(call[1], 0) or int(call[3], 0) != 1:
                continue
            address = int(call[2], 0)
            for base in stacks:
                if base <= address < base + KIB:
                    libc = ctypes.CDLL(None, use_errno=True)
                    if libc.tgkill(child.pid, int(task.name), signal.SIGTERM):
                        raise OSError(ctypes.get_errno(), "tgkill")
                    return base
        time.sleep(0.002)
    raise AssertionError(f"{child.args} worker never blocked next to its guard")


def check_signal_stack(cmd):
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as child:
        try:
            proc = Path(f"/proc/{child.pid}")
            wait_for(child, b"i")
            base = signal_blocked_worker(child, proc)
            child.stdin.write(b"1")
            wait_tag(child, b"j")
            # Include the first byte above the original mapping to catch a leaked alternate stack.
            if any(hi > base - GUARD and lo <= base + STACK for lo, hi, _ in mappings(proc)):
                raise AssertionError(f"{cmd} retained a signal stack after join")
            child.stdin.write(b"2")
            if child.wait(timeout=5):
                raise AssertionError(f"{cmd} exited with {child.returncode}")
        finally:
            if child.poll() is None:
                child.kill()


def check_probe_shape(binary, target, symbol):
    llvm_tools = ("llvm-objdump", "llvm-objdump-20", "llvm-objdump-19", "llvm-objdump-18", "llvm-objdump-17")
    tools = {
        "aarch64-linux": ("aarch64-linux-gnu-objdump", *llvm_tools, "objdump"),
        "riscv64-linux": ("riscv64-linux-gnu-objdump", *llvm_tools, "objdump"),
    }
    tool = next((shutil.which(name) for name in tools[target] if shutil.which(name)), None)
    if tool is None:
        raise AssertionError("stack probe shape check requires objdump")
    option = "--disassemble-symbols" if Path(tool).name.startswith("llvm-objdump") else "--disassemble"
    text = subprocess.check_output([tool, "-d", f"{option}={symbol}", str(binary)], text=True)
    if target == "aarch64-linux":
        if symbol == "probe_4064":
            target_probe = re.search(r"ldr\s+xzr,\s*\[x16\]", text)
        else:
            if not re.search(r"cmp\s+x15,\s*x16", text) or "b.hi" not in text:
                raise AssertionError(text)
            target_probe = re.search(r"ldr\s+xzr,\s*\[x15\]", text)
        frame = re.search(r"sub\s+sp,\s*sp,\s*x16", text)
        if not (target_probe and frame and target_probe.start() < frame.start()):
            raise AssertionError(text)
    elif target == "riscv64-linux":
        if symbol == "probe_4064":
            start = re.search(r"addi\s+t4,\s*sp,\s*(?:-0x800|-2048)", text)
            target_probe = re.search(r"ld\s+zero,\s*(?:-0x800|-2048)\(t4\)", text)
        else:
            guard = re.search(r"\bbgeu\b", text)
            loop_branch = re.search(r"\bbltu\b", text)
            target_probe = re.search(r"ld\s+zero,\s*(?:0x)?0\(t3\)", text)
            page_probe = re.search(r"ld\s+zero,\s*(?:0x)?0\(t4\)", text)
        frame = re.search(r"sub\s+sp,\s*sp,\s*t6", text)
        if symbol == "probe_4064":
            if not (start and target_probe and frame and start.start() < target_probe.start() < frame.start()):
                raise AssertionError(text)
        elif not (
            guard and page_probe and loop_branch and target_probe and frame
            and guard.start() < page_probe.start() < loop_branch.start()
            < target_probe.start() < frame.start()
        ):
            raise AssertionError(text)


def build(qq, directory, target, name, program, *flags):
    source = directory / f"{name}.qq"
    source.write_text(program)
    binary = directory / f"{target}-{name}"
    receipt = binary.with_suffix(".json")
    subprocess.run([qq, "build", *flags, "--verify-output", "--receipt", receipt, "-t", target, "-o", binary, source],
                   env=dict(os.environ, QQ_STD=str(ROOT / "std")), check=True, timeout=60)
    verified_artifact(receipt.read_bytes(), binary, target, "--release" in flags)
    return binary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if sys.platform != "linux" or not Path("/proc/self/maps").exists():
        print("SKIP Linux procfs required")
        return
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        qq = args.qq.resolve()
        for target in ("x86_64-linux", "aarch64-linux", "riscv64-linux"):
            runner = direct_runner(target, ROOT)
            if target == "x86_64-linux" and runner != ():
                qemu = shutil.which("qemu-x86_64") or shutil.which("qemu-x86_64-static")
                runner = (qemu,) if qemu else None
            if runner is None:
                print("SKIP no runner for", target)
                continue
            for flags in ([], ["--release"]):
                exe = build(qq, directory, target, "worker", PROGRAM, *flags)
                check([*runner, exe])
                signaled = build(qq, directory, target, "signal", SIGNAL_PROGRAM, *flags)
                check_signal_stack([*runner, signaled])
            if target != "x86_64-linux":
                probe = build(qq, directory, target, "probe", PROBE_PROGRAM, "--release", "-g")
                subprocess.run([*runner, probe], check=True, timeout=30)
                symbols = ("probe_5000", "probe_4064", "probe_4080", "probe_8128")
                for symbol in symbols:
                    check_probe_shape(probe, target, symbol)
            near = build(qq, directory, target, "near", NEAR_GUARD_PROGRAM, "--release", "-g")
            check_near_guard([*runner, near])
            print("PASS", target, "guard, probes, join and low-stack signal delivery")


if __name__ == "__main__":
    main()
