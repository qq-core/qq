#!/usr/bin/env python3
"""Check Darwin ARM64 signal installation, rollback and wake writes in verified code."""

import argparse
from collections import deque
from itertools import combinations, permutations
import os
from pathlib import Path
import struct
import tempfile

from unicorn import UC_HOOK_CODE, arm64_const as arm

from direct_host import direct_runner, matches_target
from test_a64_darwin_udp import ERRNO, MASK, RET, ROOT, STACK, STACK_TOP, STUBS, load_image, require
from verify_receipts import build_probe, replay_receipt

SOURCE = """\
import std/signal

main() int uses io net sync:
 first=signal.install()
 second=signal.install()
 puts("go")
 pending=signal.take()
 if signal.take()!=0: return 127
 if first:
  expected=if pending==0: -1 else: -4
  if tcp_accept(0)!=expected: return 126
 64*(first as int)+32*(second as int)+pending
"""
SIGINT, SIGTERM, SIGHUP = 2, 15, 1
SIGNALS = (SIGINT, SIGTERM, SIGHUP)
SIGNAL_MASK = sum(1 << (n - 1) for n in SIGNALS)
EINTR, EAGAIN = 4, 35
F_GETFL, F_SETFL, F_SETFD = 3, 4, 2
BOTH, RETRY = 64 + 32, 32
O_NONBLOCK, FD_CLOEXEC = 4, 1
X = tuple(getattr(arm, f"UC_ARM64_REG_X{i}") for i in range(31))
SP, PC, LR = arm.UC_ARM64_REG_SP, arm.UC_ARM64_REG_PC, arm.UC_ARM64_REG_LR


def pipe(read, write):
    ops = [("pipe", read, write)]
    for fd, flags in ((read, 0x40), (write, 0x81)):
        ops.extend([("fcntl", fd, F_GETFL, None, flags), ("fcntl", fd, F_SETFL, flags | O_NONBLOCK, 0),
                    ("fcntl", fd, F_SETFD, FD_CLOEXEC, 0)])
    return ops


def scenarios():
    # Both installs succeed, only the retry succeeds, or a failed restoration prevents retry.
    install = [("set", sig, 0) for sig in SIGNALS]
    opened = pipe(19, 27)
    yield opened + install, BOTH, 27, SIGNALS
    retry = pipe(31, 47) + install
    yield [("pipe", -1, -1)] + retry, RETRY, 47, SIGNALS
    for i in range(1, len(opened)):
        failed = opened[:i] + [(*opened[i][:-1], -1), ("close", 19), ("close", 27)]
        yield failed + retry, RETRY, 47, SIGNALS

    # A handler can still be running after restoration. Keep its pipe even on a successful rollback.
    for i, sig in enumerate(SIGNALS):
        prior = SIGNALS[:i]
        failed = opened + install[:i] + [("set", sig, -1)]
        for count in range(i + 1):
            for live in combinations(prior, count):
                restore = [("restore", n, -int(n in live)) for n in reversed(prior)]
                yield failed + restore + ([] if live else install), 0 if live else RETRY, 27, live or SIGNALS


def emulate(image, setup, status, write_fd, deliveries, *, interrupt=False, waiter=False):
    vm, start, imports = load_image(image)
    stop = STUBS + 16 * len(imports)
    vm.mem_map(STACK, STACK_TOP - STACK)
    vm.mem_map(ERRNO, 0x1000)
    vm.reg_write(SP, STACK_TOP)
    vm.reg_write(LR, stop)
    saved = {reg: 0x1234567800000000 + reg for reg in X[19:30]}
    for reg, value in saved.items():
        vm.reg_write(reg, value)
    calls = deque(setup)
    writes = deque()
    marker = bytearray()
    listener = []
    gate = None
    handler = None

    def consume(*args):
        require(calls, f"unexpected setup call {args}")
        op = calls.popleft()
        require(op[:len(args)] == args, f"expected {op}, got {args}")
        return op

    def action(sig, new, old):
        nonlocal handler
        # Distinguish restoring SIG_IGN from SIG_DFL and check the saved mask and flags too.
        previous = struct.pack("<QII", int(sig == SIGTERM), 0x10000 + sig, 0x10)
        data = vm.mem_read(new, 16)
        if not old:
            require(data == previous, f"wrong restored action for signal {sig}")
            return consume("restore", sig)[-1]
        ptr, mask, flags = struct.unpack("<QII", data)
        if handler is None:
            handler = ptr
        require((ptr, mask, flags) == (handler, SIGNAL_MASK, 0), f"bad handler or mask for signal {sig}")
        result = consume("set", sig)[-1]
        if result == 0:
            vm.mem_write(old, previous)
        elif interrupt:
            vm.emu_stop()
        return result

    def serve(name, sp, a, b, c):
        nonlocal gate
        if name == b"_signal":
            require(a == 13 and vm.mem_read(b, 4) == RET, "unexpected SIGPIPE handler")
            return 0
        if name == b"_pipe":
            _, read, write = consume("pipe")
            if read < 0:
                return -1
            vm.mem_write(a, struct.pack("<ii", read, write))
            return 0
        if name in (b"_os_unfair_lock_lock", b"_os_unfair_lock_unlock"):
            require(a and a % 4 == 0 and gate in (None, a), "unexpected listener lock")
            gate = a
            listener.append("lock" if name == b"_os_unfair_lock_lock" else "unlock")
            return 0
        if name == b"_fcntl" and (a, b) == (0, F_GETFL):
            # Without a wake, fail the second flag read under the listener lock.
            listener.append("flags")
            return -1 if "poll" in listener else 0
        if name == b"_poll":
            listener.append("poll")
            require(b == 2 and c & 0xffffffff == 0xffffffff, "unexpected accept wait")
            fds = struct.unpack("<ihhihh", vm.mem_read(a, 16))
            require(fds == (0, 1, 0, 19, 1, 0), f"unexpected listener and wake pipe {fds}")
            # The number was taken. A wake still wins, even when the listener is ready too.
            ready, wake = int(not waiter), int(bool(deliveries))
            vm.mem_write(a + 6, struct.pack("<h", ready))
            vm.mem_write(a + 14, struct.pack("<h", wake))
            return ready + wake
        if name == b"_fcntl":
            value = None if b == F_GETFL else struct.unpack("<I", vm.mem_read(sp, 4))[0]
            return consume("fcntl", a, b, value)[-1]
        if name == b"_close":
            consume("close", a)
            return 0
        if name == b"_sigaction":
            return action(a, b, c)
        if name == b"___error":
            return ERRNO
        require(name == b"_write", f"unexpected call {name!r}")
        if a == 1:
            if calls:
                raise AssertionError(f"missing signal setup before marker, next expected {calls[0]}")
            require(0 < c <= 3, f"unexpected marker size {c}")
            marker.extend(vm.mem_read(b, c))
            require(b"go\n".startswith(marker), f"bad marker {marker!r}")
            if marker == b"go\n":
                vm.emu_stop()
            return c
        require(a == write_fd and c == 1 and writes, f"unexpected wake write({a}, {b}, {c})")
        sig, result = writes.popleft()
        require(vm.mem_read(b, 1) == bytes([sig]), f"wrong wake byte for signal {sig}")
        if result < 0:
            vm.mem_write(ERRNO, struct.pack("<i", -result))
            return -1
        if waiter:
            vm.emu_stop()
        return result

    def invoke(emu, addr, _size, _data):
        sp = emu.reg_read(SP)
        require(STACK <= sp <= STACK_TOP and sp % 16 == 0, f"invalid stack at {imports[addr]!r}")
        result = serve(imports[addr], sp, *(emu.reg_read(r) for r in X[:3]))
        for reg in X[1:18]:
            emu.reg_write(reg, 0xa5a5a5a5a5a5a5a5)
        emu.reg_write(X[0], result & MASK)

    def run(pc):
        vm.emu_start(pc, stop, timeout=2_000_000, count=50_000)

    vm.hook_add(UC_HOOK_CODE, invoke, begin=STUBS, end=stop - 1)
    run(start)
    # Deliver during a failed registration before rollback, or after both installs at the marker.
    if interrupt:
        require(calls and calls[0][0] == "restore" and not marker, "expected rollback")
    else:
        require(marker == b"go\n" and not calls, f"signal setup incomplete, pending {calls}")
    require(handler, "no handler registered")
    pending = vm.context_save()
    stack = vm.reg_read(SP) - 0x400
    for sig, plan in deliveries:
        vm.reg_write(SP, stack)
        vm.reg_write(X[0], sig)
        vm.reg_write(LR, stop)
        before = [vm.reg_read(r) for r in saved]
        sentinel = struct.pack("<i", 100 + sig)
        vm.mem_write(ERRNO, sentinel)
        writes.extend((sig, value) for value in plan)
        run(handler)
        if waiter:
            # Resume the reader at the wake, before any instruction after the successful write.
            require(imports.get(vm.reg_read(PC)) == b"_write" and not writes, "missing wake")
            vm.context_restore(pending)
            break
        require(vm.reg_read(PC) == stop and vm.reg_read(SP) == stack, "signal handler did not return")
        require(before == [vm.reg_read(r) for r in saved], "handler changed callee-saved registers")
        require(not writes and vm.mem_read(ERRNO, 4) == sentinel, f"wake or errno mismatch for {sig}, {plan}")
        vm.context_restore(pending)
    run(vm.reg_read(LR))
    if interrupt:
        require(marker == b"go\n" and not calls, f"rollback incomplete, pending {calls}")
        run(vm.reg_read(LR))
    require(vm.reg_read(PC) == stop and vm.reg_read(SP) == STACK_TOP, "signal fixture did not return")
    require(all(vm.reg_read(r) == v for r, v in saved.items()), "changed callee-saved registers")
    flags = ["lock", "flags", "unlock"]
    steps = flags + ["poll"] + ([] if deliveries else flags)
    require(listener == (steps if status == BOTH else []), f"unexpected accept calls {listener}")
    expected = status + (deliveries[-1][0] if deliveries else 0)
    result = vm.reg_read(X[0]) & 0xffffffff
    require(result == expected, f"expected {expected}, got {result} after {setup} and {deliveries}")


def check(image):
    for setup, status, fd, live in scenarios():
        emulate(image, setup, status, fd, [])
        for sig in live:
            emulate(image, setup, status, fd, [(sig, [1])])
        emulate(image, setup, status, fd, [(live[-1], [-EINTR, -EINTR, 1])])
        emulate(image, setup, status, fd, [(live[0], [-EAGAIN])])
        # Every earlier registration may deliver before rollback starts.
        for op, sig, *_ in setup:
            if op == "restore":
                emulate(image, setup, status, fd, [(sig, [-EINTR, 1])], interrupt=True)
        if status == BOTH:
            # The latest pending number wins even if the pipe is already full.
            for first, last in permutations(live, 2):
                emulate(image, setup, status, fd, [(first, [1]), (last, [-EINTR, -EAGAIN])])
            for sig in live:
                emulate(image, setup, status, fd, [(sig, [1])], waiter=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", required=True, type=Path)
    qq = parser.parse_args().qq.resolve()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-darwin-signal-") as tmp:
        work = Path(tmp).resolve()
        probe = build_probe(qq, ROOT, work, settings, direct=direct_runner("x86_64-linux", ROOT) == ())
        source = work / "sequence.qq"
        source.write_text(SOURCE, encoding="utf-8")
        for release in (False, True):
            binary = work / f"signal-{release}"
            replay_receipt(qq, probe, "aarch64", source, binary, settings, release=release, cwd=ROOT)
            image = binary.read_bytes()
            require(matches_target(image, "aarch64"), "expected a Darwin ARM64 executable")
            check(image)
    print("PASS Darwin ARM64 signal installation, rollback and delivery in dev and release")


if __name__ == "__main__":
    main()
