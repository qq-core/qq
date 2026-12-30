"""Wait for Cortex-M4 traces to record the end of a test path."""

import re
import signal
import struct
import subprocess
import time


EXECUTED_PC = re.compile(r"^Trace \d+: .*?\[[\da-f]+/([\da-f]+)/", re.IGNORECASE)
STACK_PC = re.compile(r"^R12=[\da-f]{8} R13=[\da-f]{8} R14=[\da-f]{8} R15=([\da-f]{8})$", re.IGNORECASE)


def handler_pc(raw):
    if len(raw) < 16:
        raise AssertionError("Thumb image is missing its HardFault vector")
    vector, = struct.unpack_from("<I", raw, 12)
    pc = vector & ~1
    if not vector & 1 or raw[pc:pc + 2] != b"\x30\xbf":
        raise AssertionError("Thumb HardFault handler must start with WFI")
    return pc


def _wait_for_trace(work, command, trace, complete, kind, timeout):
    trace.write_bytes(b"")
    done = False
    with trace.open() as log, subprocess.Popen(command, cwd=work, stdin=subprocess.DEVNULL,
                                               stdout=subprocess.PIPE, stderr=subprocess.PIPE) as qemu:
        deadline = time.monotonic() + timeout
        try:
            while qemu.poll() is None and time.monotonic() < deadline:
                pos = log.tell()
                line = log.readline()
                if not line.endswith("\n"):
                    log.seek(pos)
                    time.sleep(0.025)
                elif complete(line):
                    done = True
                    break
        finally:
            if qemu.poll() is None:
                qemu.kill()
            stdout, stderr = qemu.communicate()
    if not done or qemu.returncode != -signal.SIGKILL:
        with trace.open("rb") as log:
            log.seek(max(0, trace.stat().st_size - 2000))
            tail = log.read().decode(errors="replace")
        raise AssertionError(f"{work}: incomplete Thumb {kind} trace, QEMU status {qemu.returncode} {stderr!r}\n{tail}")
    return subprocess.CompletedProcess(command, qemu.returncode, stdout, stderr)


def wait_for_fault(work, command, trace, handler, timeout=5):
    stage = 0

    def complete(line):
        nonlocal stage
        if stage == 0 and "Undefined Instruction" in line:
            stage = 1
        elif stage == 1 and "loading from element 3 " in line:
            stage = 2
        elif stage == 2 and (step := EXECUTED_PC.match(line)) and int(step[1], 16) == handler:
            return True
        return False

    return _wait_for_trace(work, command, trace, complete, "fault", timeout)


def wait_for_stack(work, command, trace, wait_pc, timeout=5):
    at_wait = False

    def complete(line):
        nonlocal at_wait
        if at_wait and re.match(r"^XPSR=[\da-f]{8}\s", line, re.IGNORECASE):
            return True
        match = STACK_PC.match(line)
        at_wait = bool(match and int(match[1], 16) == wait_pc)
        return False

    return _wait_for_trace(work, command, trace, complete, "stack", timeout)
