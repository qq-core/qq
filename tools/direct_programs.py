"""Run standalone test programs with their input, signal and output contracts."""
from __future__ import annotations

from pathlib import Path
import struct
import subprocess

import test_fs_range_lock as ranges
import test_fs_file_lock as locks
import test_signal_linux as signals
import test_numeric_runtime_edges as numeric
from direct_host import MissingDependency, canonical_target, require_output

DARWIN_UDP = Path("tests/qq/net_udp_darwin_abi.qq")
DARWIN_PARENT = Path("tests/qq/fs_parent_search.qq")

LOWER_READY = {"signal_accept", "signal_only", "signal_poll_ready", "signal_wait", "signal_waiters"}
UPPER_READY = {*signals.READY_CASES, "signal_cgen_accept", "signal_cgen_wait"}
REACTOR_SIGNALS = {"reactor_signal", "reactor_signal_fallback", "reactor_timer_cancel_signal"}
# These tests send POSIX signals or delete a /dev/null watch from a kernel queue.
POSIX_ONLY = LOWER_READY | UPPER_READY | REACTOR_SIGNALS | {"reactor_del_linux"}


def _fixture(source):
    # Platform exceptions and special inputs belong to individual files.
    return source.stem if source.parent == Path("tests/qq") else ""


def runnable(source, target):
    name = _fixture(source)
    if source in (DARWIN_UDP, DARWIN_PARENT):
        return canonical_target(target) == "aarch64"
    if source == Path("tests/wasm_par_start.qq"):
        return False  # Requires the wasm32 thread_spawn stub.
    if name in ("signal_accept_collision", signals.ACCEPT_TERMINAL, signals.CONNECT_TIMEOUT):
        return target.endswith("-linux")  # Requires /proc, Linux poll flags or Linux listen backlog semantics.
    if name == "signal_sleep_linux":
        return target != "x86_64-windows"
    # A signal installation failure is a runtime gap even when delivery cannot be exercised.
    return target != "x86_64-windows" or name not in POSIX_ONLY


def exercise(source, target, command, folder):
    name = _fixture(source)
    if source == DARWIN_PARENT:
        from direct_parent_search import paths
        with paths() as inputs:
            p = subprocess.run([*command, *inputs], cwd=folder, capture_output=True, timeout=30)
            return require_output(target, p.returncode, p.stdout, p.stderr, b"opened\n")
    if source == DARWIN_UDP:
        # This ABI probe needs scripted libSystem results, even on a Darwin host.
        try:
            from unicorn import UC_ARCH_ARM64, UcError, uc_arch_supported
        except (ImportError, OSError) as error:
            raise MissingDependency(f"Darwin UDP emulation needs Unicorn: {error}", name="unicorn") from error
        if not uc_arch_supported(UC_ARCH_ARM64):
            raise MissingDependency("Darwin UDP emulation needs Unicorn with ARM64 support", name="unicorn")
        from test_a64_darwin_udp import emulate

        try:
            return emulate(Path(command[-1]).read_bytes())
        except (UcError, struct.error) as error:
            raise RuntimeError(f"Darwin UDP emulation failed: {error}") from error
    if name == ranges.SOURCE.stem:
        return ranges.exercise_locks(command, target, folder)
    if name == locks.SOURCE.stem:
        return locks.exercise(command, None, folder / "locks", None)
    if name == locks.INTERP_SOURCE.stem:
        # The raw descriptor reuse check needs the interpreter's cooperative
        # scheduler. The blocking guest also runs on native threads.
        return locks.exercise_guest(command, "guest", folder / "guest")
    if name == "fs_link_count":
        from test_fs_exec_modes import exercise_link_count
        return exercise_link_count(command, folder, "unsupported" if target == "x86_64-windows" else "linked")
    if name in LOWER_READY:
        return signals.interrupt(command, marker=b"ready\n", ready_fd=name == "signal_poll_ready",
                                 expect_zero=name == "signal_waiters")
    if name in UPPER_READY:
        return signals.interrupt(command, ready_fd=name in signals.READY_CASES,
                                 expect_zero=name == "signal_accept_linux")
    if name == signals.CONNECT_TIMEOUT:
        return signals.check_connect_timeout(command)
    if name == signals.ACCEPT_TERMINAL:
        return signals.check_accept_terminal(command)
    if name == "signal_sleep_linux":
        status = signals.check_sleep(command)
        if status != 0:
            raise ValueError(f"sleep exited {status}")
        return
    if (name in REACTOR_SIGNALS
            or target.endswith("-linux") and name in ("reactor_batches_linux", "reactor_update_linux")):
        import test_reactor
        return test_reactor.exercise(command, name, cwd=folder)
    if name == "net_udp_cancel_linux":
        from test_udp_cancel import exercise_program
        return exercise_program(command, folder)
    if name == numeric.SOURCE.stem:
        return numeric.compare(command, name, numeric.EXPECTED)
    if name == numeric.FUZZ_SOURCE.stem:
        return numeric.compare(command, name, numeric.python_g15_reference())
    if name == "reactor_clock_retry_linux" and target.endswith("-linux") and len(command) == 1:
        import test_reactor
        if tracer := test_reactor.reactor_tracer():
            return test_reactor.check_clock_retry(command, target, tracer, cwd=folder)
    if name in ("linux_slab", "linux_maps"):
        from test_linux_slab import exercise as exercise_slab, exercise_maps
        run = exercise_maps if name == "linux_maps" else exercise_slab
        return run(command, target, folder)
    if name == "poll_file_fds" and target == "x86_64-windows":
        command = [*command, "windows"]
    if name == "net_udp_packet_limits_linux" and canonical_target(target) == "aarch64":
        command = [*command, "darwin"]
    timeout = 5 if name.startswith("reactor_") else 30
    p = subprocess.run(command, cwd=folder, capture_output=True, timeout=timeout)
    expected = {
        "backend_interactions": b"backend-interactions:ok\n",
        "reactor_clock_retry_linux": b"timeout\n",
    }.get(name, b"")
    require_output("program", p.returncode, p.stdout, p.stderr, expected)
