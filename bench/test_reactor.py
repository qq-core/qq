#!/usr/bin/env python3
"""Check descriptor handling, signal wakeups, and empty waits on Linux targets."""

import argparse
import os
import platform
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile

from direct_host import require_output
from direct_linux import ROOT, TARGETS, programs, started

SIGNALS = (
    "reactor_signal",
    "reactor_signal_fallback",
    "reactor_timer_cancel_signal",
)
TIMER_HEAP = "reactor_timer_cancel_heap"
TERMINATION_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
DESCRIPTORS = (
    "poll_fd_width_linux",
    "reactor_del_linux",
    "reactor_update_linux",
    "reactor_batches_linux",
    "reactor_empty_wait_linux",
)


def interrupt(command, signum):
    with started(command, cwd=ROOT, stderr=subprocess.PIPE) as proc:
        proc.send_signal(signum)
        stdout, stderr = proc.communicate(timeout=5)
        expected_stdout = f"{signum}\n".encode()
        require_output(proc.args, proc.returncode, stdout, stderr, expected_stdout)


def exercise(command, case):
    if case == "reactor_timer_cancel_signal":
        for signum in TERMINATION_SIGNALS:
            interrupt(command, signum)
    elif case in SIGNALS:
        interrupt(command, signal.SIGINT)
    elif case == "reactor_update_linux" and len(command) == 1 and (tracer := shutil.which("strace")):
        # A live watch changes in place. Closing the last reference removes the old watch.
        result = subprocess.run(
            [tracer, "-qq", "-e", "trace=epoll_ctl", *command],
            cwd=ROOT, capture_output=True, timeout=5, check=True,
        )
        if b"EPOLL_CTL_MOD" not in result.stderr or b"= -1 " in result.stderr:
            raise AssertionError((command, result.stderr))
    else:
        subprocess.run(command, cwd=ROOT, check=True, timeout=5)


def interp_reactor_batch(compiler):
    subprocess.run(
        [compiler, "run", "-t", "interp", ROOT / "tests/qq/reactor_batches_linux.qq"],
        cwd=ROOT, check=True, timeout=30,
    )
    print(f"PASS {compiler.name} interpreter reactor batch")


def stage0_native_signal_and_timer(compiler, directory):
    directory.mkdir()
    for case in SIGNALS + (TIMER_HEAP,):
        binary = directory / case
        subprocess.run(
            [compiler, "build", "--release", "-t", "native", "-o", binary,
             ROOT / "tests/qq" / f"{case}.qq"],
            cwd=ROOT, check=True, timeout=30,
        )
        exercise([str(binary)], case)
    print("PASS Stage 0 native reactor signal and timer tests")


def stage0_native_empty_wait(compiler, directory):
    if platform.system() != "Linux":
        print("SKIP Stage 0 native empty-poller wait outside Linux")
        return
    directory.mkdir()
    binary = directory / "reactor_empty_wait_linux"
    subprocess.run(
        [compiler, "build", "--release", "-t", "native", "-o", binary,
         ROOT / "tests/qq/reactor_empty_wait_linux.qq"],
        cwd=ROOT, check=True, timeout=30,
    )
    subprocess.run([str(binary)], cwd=ROOT, check=True, timeout=5)
    print("PASS Stage 0 native Linux empty-poller timeout")


def native_clock_retry(compiler, directory, targets):
    machine = platform.machine()
    target = f"{machine}-linux"
    if platform.system() != "Linux" or target not in targets:
        return
    wait_syscall = "epoll_wait" if machine == "x86_64" else "epoll_pwait"
    strace = shutil.which("strace")
    if strace is None:
        print("SKIP direct reactor clock faults without strace")
        return
    directory.mkdir()
    command, = programs(compiler, directory, ("reactor_clock_retry_linux",), (target,))
    interrupt = ["-e", f"inject={wait_syscall}:error=EINTR:when=1"]
    for args, expected, faults in (
        ([], b"timeout\n", []),
        ([], b"timeout\n", interrupt),
        ([], b"net\n", ["-e", "inject=clock_gettime:error=EPERM:when=1"]),
        ([], b"net\n", interrupt + ["-e", "inject=clock_gettime:error=EINVAL:when=2"]),
        (["zero-wake"], b"", interrupt),
    ):
        result = subprocess.run(
            [strace, "-qq", "-e", f"trace=clock_gettime,{wait_syscall}", *faults, *command, *args],
            cwd=ROOT, capture_output=True, timeout=5,
        )
        if (result.returncode, result.stdout) != (0, expected):
            raise AssertionError((args, faults, result.returncode, expected, result.stdout, result.stderr))
    print(f"PASS {target} reactor clock faults")


def c11_clock_retry(compiler, directory):
    if platform.system() != "Linux":
        return
    directory.mkdir()
    source, binary = directory / "clock.c", directory / "clock"
    subprocess.run(
        [compiler, "build", "--release", "-t", "c11", "-o", source,
         ROOT / "tests/qq/reactor_clock_retry_linux.qq"],
        cwd=ROOT, check=True, timeout=30,
    )
    subprocess.run(
        ["cc", "-std=c11", "-O2", source, ROOT / "bench/fixtures/reactor_clock_retry.c",
         "-Wl,--wrap=clock_gettime,--wrap=epoll_wait", "-pthread", "-lm", "-o", binary],
        cwd=ROOT, check=True, timeout=30,
    )
    for case, expected in (
        ("plain", b"timeout\n"),
        ("initial", b"net\n"),
        ("retry", b"net\n"),
        ("stale", b"net\n"),
        ("zero", b"timeout\n"),
        ("backwards", b"net\n"),
        ("expired", b"timeout\n"),
        ("zero-wake", b""),
    ):
        result = subprocess.run([binary, case], env={"QQ_REACTOR_CASE": case}, capture_output=True,
                                cwd=ROOT, timeout=5)
        if (result.returncode, result.stdout, result.stderr) != (0, expected, b""):
            raise AssertionError((case, result.returncode, expected, result.stdout, result.stderr))
    print(f"PASS {compiler.name} C11 reactor clock faults")


def interp_wake_pair(compiler):
    subprocess.run([compiler, "run", "-t", "interp", ROOT / "bench/fixtures/reactor_wake_pair_posix.qq"],
                   cwd=ROOT, check=True, timeout=30)
    print(f"PASS {compiler.name} POSIX interpreter wake pair")


def _static_elf(binary):
    # LD_PRELOAD needs a program interpreter. Keep unknown formats on the strict path.
    with binary.open("rb") as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:7] != b"\x7fELF\x02\x01\x01":
            return False
        size = int.from_bytes(header[54:56], "little")
        count = int.from_bytes(header[56:58], "little")
        if size != 56 or count in (0, 0xffff):
            return False
        stream.seek(int.from_bytes(header[32:40], "little"))
        table = stream.read(size * count)
    kinds = {int.from_bytes(table[i:i + 4], "little") for i in range(0, len(table), size)}
    return len(table) == size * count and 1 in kinds and 3 not in kinds  # PT_LOAD without PT_INTERP


def fallback_wait(compiler, directory):
    fixture = ROOT / "bench" / "fixtures" / "reactor_fallback_wait.qq"
    preload = directory / "reactor-fallback.so"
    if not preload.exists():
        subprocess.run(
            ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
             fixture.with_name("reactor_fallback_clock.c"), "-o", preload, "-ldl"],
            cwd=ROOT, check=True, timeout=30,
        )
    sdk = {"QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1"}
    binary = directory / f"fallback-{compiler.name}"
    subprocess.run([compiler, "build", "--release", "-t", "native", "-o", binary, fixture],
                   cwd=ROOT, env=dict(os.environ, **sdk), check=True, timeout=60)
    for command, first, indefinite in (
        ([compiler, "run", "--release", "-t", "interp", fixture, "--"], 10000, 10000),
        ([binary], 15000, -1),
    ):
        static = _static_elf(command[0])
        if static:
            print(f"{command[0].name} uses real poll deadlines without LD_PRELOAD")
        for mode, windows in (("ready", (first, 5000)), ("wake", (indefinite, indefinite)),
                              ("short" if static else "expired", (first, 5000))):
            settings = dict(os.environ, **sdk)
            if static:
                windows = ()
            else:
                # The loader splits paths containing spaces or colons.
                settings.update(LD_PRELOAD=f"./{preload.name}", QQ_REACTOR_FALLBACK_CASE=mode)
            result = subprocess.run([*command, mode], cwd=directory, env=settings,
                                    capture_output=True, timeout=10)
            expected = "".join(f"reactor fallback poll {ms}\n" for ms in windows).encode()
            if (result.returncode, result.stdout, result.stderr) != (0, b"", expected):
                raise AssertionError((mode, result, expected))
    print(f"PASS {compiler.name} fallback reactor deadline, readiness and wakeup")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--stage0-native-qqc", type=Path,
                        help="also run reactor fixtures via Stage 0 interpreter and native C11")
    parser.add_argument("--targets", nargs="+", choices=TARGETS, default=TARGETS)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_reactor_") as directory:
        temp = Path(directory).resolve()
        cases = SIGNALS + (TIMER_HEAP,) + DESCRIPTORS
        for command in programs(args.qq.resolve(), temp, cases, args.targets, a64_cpu="cortex-a53"):
            exercise(command, Path(command[-1]).name)
        interp_reactor_batch(args.qq.resolve())
        native_clock_retry(args.qq.resolve(), temp / "clock-retry", args.targets)
        c11_clock_retry(args.qq.resolve(), temp / "clock-retry-selfhost")
        if platform.system() == "Linux":
            for compiler in filter(None, (args.qq, args.stage0_native_qqc)):
                fallback_wait(compiler.resolve(), temp)
        if args.stage0_native_qqc:
            interp_reactor_batch(args.stage0_native_qqc.resolve())
            c11_clock_retry(args.stage0_native_qqc.resolve(), temp / "clock-retry-stage0")
            stage0_native_signal_and_timer(str(args.stage0_native_qqc.resolve()),
                                           temp / "stage0-native")
            stage0_native_empty_wait(str(args.stage0_native_qqc.resolve()),
                                     temp / "stage0-native-empty-wait")
    print(f"PASS poll and reactor tests on {len(args.targets)} targets")
    if os.name == "posix":
        interp_wake_pair(args.qq.resolve())
        if args.stage0_native_qqc:
            interp_wake_pair(args.stage0_native_qqc.resolve())


if __name__ == "__main__":
    main()
