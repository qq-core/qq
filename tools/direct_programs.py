"""Run standalone test programs with their input, signal and output contracts."""
from __future__ import annotations

import signal
import subprocess
import sys

from direct_linux import started
import test_numeric_runtime_edges as numeric

LOWER_READY = {"signal_accept", "signal_only", "signal_poll_ready", "signal_wait", "signal_waiters"}
UPPER_READY = {
    "signal_accept_linux", "signal_cgen_accept", "signal_cgen_wait", "signal_linux", "signal_waiters_linux",
}
REACTOR_SIGNALS = {"reactor_signal", "reactor_signal_fallback", "reactor_timer_cancel_signal"}
# These tests send POSIX signals or delete a /dev/null watch from a kernel queue.
POSIX_ONLY = LOWER_READY | UPPER_READY | REACTOR_SIGNALS | {"reactor_del_linux"}


def runnable(source, target):
    name = source.stem
    if name == "wasm_par_start":
        return False  # Requires the wasm32 thread_spawn stub.
    if name in ("signal_accept_collision", "signal_accept_terminal_linux"):
        return target.endswith("-linux")  # The fixtures require /proc or Linux poll flags.
    if name == "signal_sleep_linux":
        return target != "x86_64-windows"
    # A signal installation failure is a runtime gap even when delivery cannot be exercised.
    return target != "x86_64-windows" or name not in POSIX_ONLY


def interrupt(command, name):
    marker = b"ready\n" if name in LOWER_READY else b"READY\n"
    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        with started(command, marker=marker, stdin=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            if name in ("signal_poll_ready", "signal_linux", "signal_waiters_linux", "signal_accept_linux"):
                proc.stdin.write(b"x")
                proc.stdin.flush()
            proc.send_signal(signum)
            proc.wait(timeout=5)
            out, err = proc.communicate(timeout=1)
            expected = 0 if name in ("signal_waiters", "signal_accept_linux") else signum
            if (proc.returncode, out, err) != (expected, b"", b""):
                raise ValueError(f"{signum.name} exit {proc.returncode}, stdout {out[:120]!r}, stderr {err[:120]!r}")


def exercise(source, command, folder):
    name = source.stem
    if name in LOWER_READY or name in UPPER_READY:
        return interrupt(command, name)
    if name == "signal_accept_terminal_linux":
        from test_signal_linux import check_accept_terminal
        return check_accept_terminal(command)
    if name == "signal_sleep_linux":
        from test_signal_linux import check_sleep
        status = check_sleep(command)
        if status != 0:
            raise ValueError(f"sleep exited {status}")
        return
    if name in REACTOR_SIGNALS:
        import test_reactor
        return test_reactor.exercise(command, name)
    if name == numeric.SOURCE.stem:
        return numeric.compare(command, name, numeric.EXPECTED)
    if name == numeric.FUZZ_SOURCE.stem:
        return numeric.compare(command, name, numeric.python_g15_reference())
    options = {}
    # QEMU, Wine and non-Linux hosts have different address space requirements.
    if name == "linux_slab" and len(command) == 1 and sys.platform == "linux":
        from test_linux_slab import limit_heap
        options["preexec_fn"] = limit_heap
    timeout = 5 if name.startswith("reactor_") else 30
    p = subprocess.run(command, cwd=folder, capture_output=True, timeout=timeout, **options)
    expected = {
        "backend_interactions": b"backend-interactions:ok\n",
        "linux_slab": b"ok\n",
        "reactor_clock_retry_linux": b"timeout\n",
    }.get(name, b"")
    status = 186 if name == "signal_sha256_wasm" else 0
    if (p.returncode, p.stdout, p.stderr) != (status, expected, b""):
        raise ValueError(f"exit {p.returncode}, stdout {p.stdout[:160]!r}, stderr {p.stderr[:160]!r}")
