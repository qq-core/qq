"""Command timing and per-process peak resident memory for the benchmark suites.

>>> cmd = [sys.executable, "-c", "print(42)"]
>>> median, minimum, result = bench(cmd, runs=1, warmup=0)
>>> median == minimum and result.stdout.strip() == "42"
True
>>> size = peak_rss(cmd)
>>> size is None or size > 0
True
"""
import os
import platform
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BENCH_QQ = os.path.join(ROOT, "bench", "kernels", "mix.qq")
RUST_OPT = ("rustc", "-C", "opt-level=3")
RUN_A64 = sys.platform == "darwin" and platform.machine() == "arm64"


# Ignore user site packages and Python startup settings such as allocation tracing.
PYTHON_FLAGS = ("-I",)

# An empty target setting selects the Go toolchain default for this host.
GO_TARGET_DEFAULTS = dict(GOOS="", GOARCH="", GOAMD64="", GOARM64="", GOEXPERIMENT="")
GO_BUILD_OVERRIDES = dict(GOENV="off", GOFLAGS="", GOWORK="off", **GO_TARGET_DEFAULTS)
GO_RUNTIME_UNSET = ("GODEBUG", "GOGC", "GOMAXPROCS", "GOMEMLIMIT")


def compiler_env(env=None):
    # Clang can rewrite recorded flags such as -O3 after parsing the command line.
    source = os.environ if env is None else env
    if "CCC_OVERRIDE_OPTIONS" not in source:
        return env
    child = dict(source)
    del child["CCC_OVERRIDE_OPTIONS"]
    return child


def go_runtime_env():
    # Use Go's default runtime settings and pass the same environment to every program.
    child = os.environ.copy()
    for key in GO_RUNTIME_UNSET:
        child.pop(key, None)
    return child


def go_build_env():
    # The Go tool itself is a Go program. Keep its selected toolchain and cache.
    child = go_runtime_env()
    child.update(GO_BUILD_OVERRIDES)
    return compiler_env(child)


def cpu_model():
    try:
        if sys.platform == "darwin":
            return subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True,
                                           stderr=subprocess.DEVNULL).strip() or None
        if sys.platform == "linux":
            with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as info:
                for line in info:
                    key, _, value = line.partition(":")
                    if key.strip() == "model name" and value.strip():
                        return value.strip()
    except (OSError, subprocess.CalledProcessError):
        pass
    return None


def cpu_affinity():
    try:
        return sorted(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return None


def host():
    """Report the process affinity alongside the machine's logical CPU count.

    >>> from unittest.mock import patch
    >>> with patch("os.sched_getaffinity", return_value={12, 3}, create=True):
    ...     "CPU affinity 3,12" in host()
    True
    """
    system = f"{platform.system()} {platform.release()}"
    if sys.platform == "darwin":
        system = f"macOS {platform.mac_ver()[0]}"
    details = [system]
    if model := cpu_model():
        details.append(model)
    if count := os.cpu_count():
        details.append(f"{count} logical CPUs")
    if cpus := cpu_affinity():
        details.append("CPU affinity " + ",".join(map(str, cpus)))
    return f"{platform.machine()} ({', '.join(details)})"


def require_tools(*names):
    missing = [name for name in names if not shutil.which(name)]
    if missing:
        raise SystemExit(f"Missing executable(s): {', '.join(missing)}")


def run(cmd, cwd=ROOT, env=None, ok_codes=(0,), *, text=True):
    p = subprocess.run(cmd, cwd=cwd, env=compiler_env(env), capture_output=True, text=text)
    if p.returncode not in ok_codes:
        msg = (p.stderr + p.stdout).strip()
        if not text:
            msg = msg.decode(errors="replace")
        raise RuntimeError(f"{msg}\nExit {p.returncode}: {' '.join(map(str, cmd))}".strip())
    return p


def timed_run(cmd, *, cwd=None, env=None, check=True, timeout=60):
    """Time a CLI process through exit, including startup and both output pipes."""
    # POSIX timed waits can add milliseconds of polling sleep after the last read.
    # In these single-threaded drivers, bound the blocking wait with a separate alarm.
    def expired(signum, frame):
        raise subprocess.TimeoutExpired(cmd, timeout)

    alarm = os.name == "posix"
    if alarm:
        if signal.getitimer(signal.ITIMER_REAL)[0] or signal.SIGALRM in signal.pthread_sigmask(signal.SIG_BLOCK, ()):
            raise RuntimeError("Benchmark timing requires an available, unblocked alarm")
        previous = signal.signal(signal.SIGALRM, expired)
    try:
        start = time.perf_counter_ns()
        with subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            try:
                if alarm:
                    signal.setitimer(signal.ITIMER_REAL, timeout)
                out, err = child.communicate(timeout=None if alarm else timeout)
            except BaseException:
                child.kill()
                raise
            finally:
                if alarm:
                    signal.setitimer(signal.ITIMER_REAL, 0)
        elapsed = time.perf_counter_ns() - start
    finally:
        if alarm:
            signal.signal(signal.SIGALRM, previous)
    result = subprocess.CompletedProcess(cmd, child.returncode, out, err)
    if check:
        result.check_returncode()
    return result, elapsed


def bench(cmd, runs=5, warmup=2, cwd=ROOT, env=None, ok_codes=(0,), stable=True):
    return bench_group({0: cmd}, runs, warmup, cwd, env, ok_codes, stable)[0]


def round_orders(commands, runs, warmup):
    """Balance three to five programs by position and predecessor. Rotate other group sizes.

    >>> from itertools import combinations, permutations
    >>> from collections import Counter
    >>> rows = list(round_orders("ABC", 6, 2))[2:]
    >>> set(rows) == set(permutations("ABC"))
    True
    >>> stream = rows[-1][-1:] + sum(rows, ())
    >>> Counter(zip(stream, stream[1:])) == {p: 3 for p in permutations("ABC", 2)}
    True
    >>> rows = list(round_orders("ABCD", 12, 1))
    >>> pairs = set(permutations("ABCD", 2))
    >>> {(x[-1], y[0]) for x, y in zip(rows, rows[1:])} == pairs
    True
    >>> for i in (1, 5, 9):
    ...     block = rows[i:i+4]
    ...     assert all(set(col) == set("ABCD") for col in zip(*block))
    ...     assert {p for row in block for p in zip(row, row[1:])} == pairs
    >>> warm, *rows = round_orders("ABCDE", 10, 1)
    >>> joins = [tuple(sorted((x[-1], y[0]))) for x, y in zip([warm, *rows], rows)]
    >>> sorted(joins) == list(combinations("ABCDE", 2))
    True
    >>> all(Counter(col) == Counter("ABCDE" * 2) for col in zip(*rows))
    True
    >>> Counter(p for row in rows for p in zip(row, row[1:])) == {p: 2 for p in permutations("ABCDE", 2)}
    True
    """
    order = tuple(commands)
    if len(order) == 5:
        # A Williams design for an odd number of treatments needs both directions.
        first = (0, 1, 4, 2, 3)
        for i in range(-warmup, runs):
            # Keep the start rotating in both halves so every pair meets once between rounds.
            step = 1 if i % 10 < 5 else -1
            yield tuple(order[(i + step * j) % 5] for j in first)
        return
    if len(order) == 3:
        # All six permutations, with each transition between rounds once.
        a, b, c = order
        rows = ((a, b, c), (a, c, b), (c, b, a), (b, a, c), (b, c, a), (c, a, b))
    elif len(order) == 4:
        # Three four-round blocks also balance transitions between rounds.
        a, b, c, d = order
        rows = (
            (c, d, a, b), (d, b, c, a), (b, a, d, c), (a, c, b, d),
            (a, c, d, b), (c, b, a, d), (b, d, c, a), (d, a, b, c),
            (b, d, a, c), (d, c, b, a), (c, a, d, b), (a, b, c, d),
        )
    else:
        for _ in range(warmup + runs):
            yield order
            order = order[1:] + order[:1]
        return

    # Count warmups backwards so measured rounds always start at row zero.
    for i in range(-warmup, runs):
        yield rows[i % len(rows)]


def bench_group(commands, runs=5, warmup=2, cwd=ROOT, env=None, ok_codes=(0,), stable=True, *,
                after_run=None, text=True):
    """Check each program against its own previous output. Run the hook outside each timing, including warmups."""
    # Prepare a copy once, outside the timed section, if the driver has an override.
    env = compiler_env(env)
    times = {key: [] for key in commands}
    last = {}
    for i, order in enumerate(round_orders(commands, runs, warmup)):
        for key in order:
            cmd = commands[key]
            start = time.perf_counter_ns()
            p = run(cmd, cwd, env, ok_codes, text=text)
            elapsed = time.perf_counter_ns() - start
            if i >= warmup:
                times[key].append(elapsed / 1e6)
            prev = last.get(key)
            if prev and (prev.returncode != p.returncode or (stable and prev.stdout != p.stdout)):
                raise RuntimeError(f"Inconsistent results for {cmd[0]} on run {i + 1}")
            last[key] = p
            if after_run is not None:
                after_run(key, cmd)
    return {key: (statistics.median(ts), min(ts), last[key]) for key, ts in times.items()}


# Keep each implementation accountable even if all the others produce the same wrong answer.
CHECKSUMS = {
    "mix_work": "9505040092296301030",
    "fib_rec": "39088169",
    "sieve": "664579",
    "quicksort": "11967800814192682585",
    "matmul": "34350821377536",
    "hashmap": "568497743389876",
    "byte_scan": "3746157612040978584",
    "par_mix": "7844695718311162781",
    "par_mix_dyn": "7844695718311162781",
    "div_mix": "985808928293402039",
    "iface_disp": "674857985",
}


def bench_kernel(name, binaries, runs=5, *, args=(), env=None):
    expected = CHECKSUMS[name]
    # Text mode normalizes CR and CRLF, hiding byte differences even between successive rounds.
    results = bench_group({key: [exe, *args] for key, exe in binaries.items()}, runs, env=env, text=False)
    line = (expected + "\n").encode()
    for key, (_, _, result) in results.items():
        if result.stdout != line:
            raise AssertionError(f"{name} / {key}: expected {line!r}, got {result.stdout!r}")
    return {key: f"{med:.2f} / {mn:.2f}" for key, (med, mn, _) in results.items()}, expected


def gnu_time():
    """Find a working GNU time, including when the benchmark changes directories."""
    timer = shutil.which("time")
    if not timer:
        return None
    try:
        version = subprocess.run([timer, "--version"], capture_output=True)
    except OSError:
        return None
    if version.returncode or b"gnu time" not in version.stdout.lower():
        return None
    return os.path.abspath(timer)


def peak_rss(cmd, cwd=ROOT, env=None):
    """Return peak RSS in bytes, or None when an independent reading is unavailable."""
    env = compiler_env(env)
    if sys.platform == "linux":
        # A direct wait4 can include the Python driver's resident pages from before exec.
        timer = gnu_time()
        if not timer:
            return None
        with tempfile.TemporaryDirectory(prefix="qq-rss-") as tmp:
            path = os.path.join(tmp, "peak")
            measured = subprocess.run(
                [timer, "-f", "%M", "-o", path, "--", *map(str, cmd)],
                cwd=cwd, env=env, stdout=subprocess.DEVNULL,
            )
            if measured.returncode:
                raise subprocess.CalledProcessError(measured.returncode, cmd)
            with open(path, encoding="ascii") as output:
                value = output.read().strip()
            if not value.isdigit():
                raise RuntimeError(f"GNU time returned invalid RSS: {value!r}")
            return int(value) * 1024 or None
    if sys.platform != "darwin" or not hasattr(os, "wait4"):
        return None
    # Only RSS is needed here. Leave stderr visible and avoid pipes while waiting.
    with subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.DEVNULL) as child:
        _, status, usage = os.wait4(child.pid, 0)
        child.returncode = os.waitstatus_to_exitcode(status)
        if child.returncode:
            raise subprocess.CalledProcessError(child.returncode, cmd)
        return usage.ru_maxrss or None


def fmt_rss(size):
    return f"{size / (1024 * 1024):.2f} MiB" if size is not None else "—"
