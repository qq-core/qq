#!/usr/bin/env python3
"""Check descriptor handling, signal wakeups, and empty waits on Linux targets."""

import argparse
import os
import platform
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile

from direct_host import require_output, strace_can_trace
from direct_linux import ROOT, TARGETS, programs, started

SIGNALS = (
    "reactor_signal",
    "reactor_signal_fallback",
    "reactor_timer_cancel_signal",
)
TIMER_HEAP = "reactor_timer_cancel_heap"
DESCRIPTORS = (
    "poll_fd_width_linux",
    "reactor_del_linux",
    "reactor_update_linux",
    "reactor_remove_linux",
    "reactor_batches_linux",
    "reactor_empty_wait_linux",
)


def interrupt(command, signum):
    with started(command, cwd=ROOT, stderr=subprocess.PIPE) as proc:
        proc.send_signal(signum)
        stdout, stderr = proc.communicate(timeout=5)
        expected_stdout = f"{signum}\n".encode()
        require_output(proc.args, proc.returncode, stdout, stderr, expected_stdout)


def reactor_tracer():
    if tool := shutil.which("strace"):
        tool = os.path.abspath(tool)
        if strace_can_trace(tool):
            return tool


def check_updates(command, trace, *, remove, failed=False):
    # The last slot must drop its watch before close can recycle the descriptor.
    calls = []
    closed = {}
    fault = 2 if remove else 11
    for line in trace.splitlines():
        if calls and (match := re.fullmatch(rb"close\((\d+)\)\s+= 0", line)):
            closed.setdefault(match[1], len(calls))
        if line.startswith(b"epoll_ctl("):
            status = rb"-1 EIO .*" if failed and len(calls) == fault else b"0"
            call = re.fullmatch(rb"epoll_ctl\((\d+), EPOLL_CTL_(\w+), (\d+), "
                                rb"(?:NULL|0x[0-9a-f]+|\{events=([^,]+), .*\})\)\s+= " + status, line)
            if not call:
                raise AssertionError((command, trace))
            calls.append(call.groups())
    if len(calls) != (4 + failed if remove else 17):
        raise AssertionError((command, trace))
    poller, op, fd, mask = calls[2]
    if (op, mask, closed.get(fd)) != (b"DEL", None, 3):
        raise AssertionError((command, trace))
    if remove:
        # The spare socket only needs a second ADD if a failed DEL forced a new queue.
        spare = calls[0 if calls[1][2] == fd else 1][2]
        if len({poller, fd, spare}) != 3 or set(calls[:2]) != {
            (poller, b"ADD", spare, b"EPOLLOUT"),
            (poller, b"ADD", fd, b"EPOLLIN|EPOLLOUT"),
        }:
            raise AssertionError((command, trace))
        queue = calls[3][0] if failed else poller
        expected = {(queue, b"ADD", fd, b"EPOLLIN")}
        if failed:
            if closed.get(poller) != 3:
                raise AssertionError((command, trace))
            expected.add((queue, b"ADD", spare, b"EPOLLOUT"))
        if set(calls[3:]) != expected:
            raise AssertionError((command, trace))
        return
    if calls[:7] != [
        (poller, b"ADD", fd, b"EPOLLIN"),
        (poller, b"MOD", fd, b"EPOLLOUT"),
        (poller, b"DEL", fd, None),
        (poller, b"ADD", fd, b"EPOLLIN"),
        (poller, b"MOD", fd, b"EPOLLIN|EPOLLOUT"),
        (poller, b"MOD", fd, b"EPOLLIN"),
        (poller, b"DEL", fd, None),
    ]:
        raise AssertionError((command, trace))
    # Three peers stop before their next poll. The survivor rearms twice, then finishes.
    runtime = calls[11][0]
    waiting, expired, writable = (call[2] for call in calls[11:14])
    owner = calls[14][2]
    sockets = [waiting, expired, writable, owner]
    queue = calls[14][0] if failed else runtime
    if failed and closed.get(runtime) != 14:
        raise AssertionError((command, trace))
    if len({poller, fd, runtime, *sockets}) != 7 or set(calls[7:11]) != {
        (runtime, b"ADD", waiting, b"EPOLLIN"),
        (runtime, b"ADD", expired, b"EPOLLIN"),
        (runtime, b"ADD", writable, b"EPOLLOUT"),
        (runtime, b"ADD", owner, b"EPOLLIN"),
    } or calls[11:] != [
        (runtime, b"DEL", waiting, None),
        (runtime, b"DEL", expired, None),
        (runtime, b"DEL", writable, None),
        (queue, b"ADD" if failed else b"MOD", owner, b"EPOLLIN"),
        (queue, b"MOD", owner, b"EPOLLOUT"),
        (queue, b"DEL", owner, None),
    ] or [closed.get(sock) for sock in sockets] != [12, 13, 14, 17]:
        raise AssertionError((command, trace))


def check_recovery(command, trace):
    calls = re.findall(rb"^(epoll_wait|epoll_pwait|poll|ppoll)\(", trace, re.MULTILINE)
    waits = ["epoll" if call.startswith(b"epoll") else "poll" for call in calls]
    zero_masks = ["poll", "poll", "epoll", "epoll"]
    wide_fd = ["poll", "epoll"]
    rejected_file = ["poll", "poll", "epoll"]
    packed = ["epoll", "poll", "poll", "epoll", "epoll"]
    closed = ["poll", "poll", "epoll"]
    idle = ["poll", "poll", "epoll"]
    # The raw delete and main poller use one queue each. The closed and idle slots each reopen once.
    expected = ["epoll", *zero_masks, *wide_fd, *rejected_file, *packed, *closed, *idle]
    if trace.count(b"epoll_create1(") != 6 or waits != expected:
        raise AssertionError((command, trace))


def check_batches(command, tracer, run):
    with tempfile.TemporaryDirectory() as directory:
        trace = Path(directory) / "batches"
        calls = "poll,ppoll,epoll_create1,epoll_wait,epoll_pwait"
        args = [tracer, "-qq", "-o", trace, "-e", f"trace={calls}"]

        def check(mode, widths, queues, minimum, stdin=None):
            run([*args, *command, mode], stdin=stdin)
            lines = trace.read_bytes().splitlines()
            polls = [line for line in lines if line.startswith((b"poll(", b"ppoll("))]
            waits = sum(line.startswith((b"epoll_wait(", b"epoll_pwait(")) for line in lines)
            opens = sum(line.startswith(b"epoll_create1(") for line in lines)
            if opens != queues or waits < minimum or len(polls) != len(widths):
                raise AssertionError((command, mode, lines))
            for line, width in zip(polls, widths):
                if f"], {width}, ".encode() not in line:
                    raise AssertionError((command, mode, line, width))

        check("mixed", [2, 2, 2], 2, 5)
        check("retained", [], 1, 3)
        # Preserve the original pipe watch after the child closes stdin. Only the stale turn needs a full poll.
        read, write = os.pipe()
        with os.fdopen(read, "rb") as source, os.fdopen(write, "wb", buffering=0) as sink:
            sink.write(b"x")
            check("recover", [2, 2, 67, 2, 2, 3, 3], 2, 3, source)


def exercise(command, case, *, cwd=ROOT):
    def run(args, *, stdin=None):
        result = subprocess.run(args, cwd=cwd, stdin=stdin, capture_output=True, timeout=5)
        require_output(case, result.returncode, result.stdout, result.stderr)

    if case == "reactor_timer_cancel_signal":
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            interrupt(command, signum)
    elif case in SIGNALS:
        interrupt(command, signal.SIGINT)
    elif (case in ("reactor_update_linux", "reactor_remove_linux", "reactor_del_linux")
          and len(command) == 1 and (tracer := reactor_tracer())):
        # Keep the trace separate from the program's own output.
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "epoll"
            updates = case != "reactor_del_linux"
            calls = "epoll_ctl,close" if updates else "epoll_create1,epoll_wait,epoll_pwait,poll,ppoll"
            args = [tracer, "-qq", "-X", "abbrev", "-e", f"trace={calls}", "-o", trace]
            run([*args, *command])
            if updates:
                remove = case == "reactor_remove_linux"
                check_updates(command, trace.read_bytes(), remove=remove)
                fault = 3 if remove else 12
                run([*args, "-e", f"inject=epoll_ctl:error=EIO:when={fault}", *command])
                check_updates(command, trace.read_bytes(), remove=remove, failed=True)
            else:
                check_recovery(command, trace.read_bytes())
    else:
        run(command)
        if case == "reactor_batches_linux" and len(command) == 1 and (tracer := reactor_tracer()):
            check_batches(command, tracer, run)
            # Interrupt each write once, then fail alternate writes to test recovery.
            for fault, args in (("error=EINTR", []), ("error=EIO", ["wake-write"]), ("retval=1", ["wake-write"])):
                run([tracer, "-qq", "-o", os.devnull, "-e", "trace=write", "-e",
                     f"inject=write:{fault}:when=1+2", *command, *args])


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
    strace = reactor_tracer()
    if strace is None:
        print("SKIP direct reactor clock faults without working strace")
        return
    directory.mkdir()
    command, = programs(compiler, directory, ("reactor_clock_retry_linux",), (target,))
    check_clock_retry(command, target, strace)
    print(f"PASS {target} reactor clock faults")


def check_clock_retry(command, target, strace, *, cwd=ROOT):
    wait_syscall = "epoll_wait" if target == "x86_64-linux" else "epoll_pwait"
    trace = [strace, "-qq", "-o", os.devnull, "-e", f"trace=clock_gettime,{wait_syscall}"]
    interrupt = ["-e", f"inject={wait_syscall}:error=EINTR:when=1"]
    for args, expected, faults in (
        ([], b"timeout\n", []),
        ([], b"timeout\n", interrupt),
        ([], b"net\n", ["-e", "inject=clock_gettime:error=EPERM:when=1"]),
        ([], b"net\n", interrupt + ["-e", "inject=clock_gettime:error=EINVAL:when=2"]),
        (["zero-wake"], b"", interrupt),
    ):
        prefix = [*trace, *faults] if faults else []
        result = subprocess.run([*prefix, *command, *args], cwd=cwd, capture_output=True, timeout=5)
        require_output(("reactor_clock_retry_linux", args, faults), result.returncode, result.stdout,
                       result.stderr, expected)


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
        ["cc", "-std=c11", "-O2", "-Werror", source, ROOT / "bench/fixtures/reactor_clock_retry.c",
         "-Wl,--wrap=clock_gettime,--wrap=epoll_wait", "-pthread", "-lm", "-o", binary],
        cwd=ROOT, check=True, timeout=30,
    )
    for case, expected in (
        ("plain", b"timeout\n"),
        ("initial", b"net\n"),
        ("retry", b"net\n"),
        ("stale", b"net\n"),
        ("zero", b"timeout\n"),
        ("max-ns", b"timeout\n"),
        ("bad-nanos", b"net\n"),
        ("negative-seconds", b"net\n"),
        ("overflow", b"net\n"),
        ("backwards", b"net\n"),
        ("expired", b"timeout\n"),
        ("zero-wake", b""),
        ("task-timer", b""),
        ("poll-timeout", b""),
        ("zero-deadline", b""),
        ("wake-clock", b""),
        ("read-clock", b""),
        ("slice-backwards", b""),
        ("timer-clock", b""),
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


def fallback_wait(compiler, directory):
    from linux_clock import build_clock, poll_clock

    def limit_fds():
        import resource
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))

    fixture = ROOT / "bench" / "fixtures" / "reactor_fallback_wait.qq"
    preload = directory / "reactor-fallback.so"
    if not preload.exists():
        build_clock(fixture.with_name("reactor_fallback_clock.c"), preload, cc="cc", timeout=30)
    sdk = {"QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1"}
    binary = directory / f"fallback-{compiler.name}"
    subprocess.run([compiler, "build", "--release", "-t", "native", "-o", binary, fixture],
                   cwd=ROOT, env=dict(os.environ, **sdk), check=True, timeout=60)
    for mode in ("ready", "wake"):
        subprocess.run([binary, mode, "limited"], cwd=directory, check=True, timeout=5, preexec_fn=limit_fds)
    for command, first, indefinite in (
        ([compiler, "run", "--release", "-t", "interp", fixture, "--"], 10000, 10000),
        ([binary], 15000, -1),
    ):
        clock = poll_clock(command[0], preload)
        cases = [("ready", (first, 5000)), ("wake", (indefinite, indefinite)),
                 ("expired" if clock else "short", (first, 5000))]
        if clock and command == [binary]:
            cases.append(("mixed", (0,)))
        for mode, windows in cases:
            settings = dict(os.environ, **sdk, **clock)
            if clock:
                settings["QQ_REACTOR_FALLBACK_CASE"] = mode
            else:
                windows = ()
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
