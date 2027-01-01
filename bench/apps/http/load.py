"""Run a closed-loop HTTP/1.1 batch, including connection establishment."""

from bisect import bisect_left
from contextlib import contextmanager, nullcontext
import gzip
from hashlib import sha256
from heapq import heappop, heappush, heapreplace
import math
import os
from operator import itemgetter
from pathlib import Path
import re
try:
    import resource
except ImportError:
    resource = None
import selectors
from struct import pack
import subprocess
from tempfile import mkdtemp
import time

if __package__:
    from .check import check_workloads, contract, probe, require, response_sizes, usage
else:
    from check import check_workloads, contract, probe, require, response_sizes, usage

CLIENT_USAGE = ("wall_ns", "user_us", "system_us")
RSS = {"vmhwm_kib": "VmHWM", "peak_kib": "wait4 peak", "end_kib": "End RSS"}
PERCENTILES = {"p50": 5000, "p99": 9900, "p99.9": 9990, "p99.99": 9999}
HEADER = b"request-start,DNS,DNS+dialup,Response-delay,request-duration,bytes,status"
WINDOW_CLIENT = "oha 1.17.0"
WINDOW_MIN_STARTS = 10_000
AFTER_FIRST_REPLIES = "p999_after_first_replies_us"
MIN_AFTER_FIRST_REPLIES = 10_000
CLIENT_TIMEOUT_SECONDS = 120


def cpu_list(cpus):
    return ",".join(map(str, cpus))


def port_line(pipe, timeout=10):
    deadline = time.monotonic() + timeout
    line = b""
    with selectors.DefaultSelector() as sel:
        sel.register(pipe, selectors.EVENT_READ)
        while b"\n" not in line:
            remaining = deadline - time.monotonic()
            require(remaining > 0 and sel.select(remaining), "server readiness timeout")
            part = os.read(pipe.fileno(), 80 - len(line))
            require(part, ("missing or oversized readiness line", line))
            line += part
    name, port = line.split()
    require(name == b"PORT" and port.isdigit() and 1 <= int(port) <= 65535, line)
    return int(port)


@contextmanager
def server_process(launcher, exe):
    children = Path(f"/proc/{launcher}/task/{launcher}/children").read_text().split()
    require(len(children) == 1 and children[0].isdecimal(), "expected a single server child")
    # Keep the proc directory open so exit and PID reuse cannot switch the sampled process.
    proc = os.open(Path("/proc") / children[0], os.O_RDONLY | os.O_DIRECTORY)
    try:
        require(Path(os.readlink("exe", dir_fd=proc)) == exe.resolve(strict=True), "unexpected server executable")
        yield proc, children[0]
    finally:
        os.close(proc)


def check_affinity(proc, leader, cpus):
    # Server threads may pin themselves to a subset of the requested CPUs.
    allowed = sum(1 << cpu for cpu in set(cpus))
    tasks = os.open("task", os.O_RDONLY | os.O_DIRECTORY, dir_fd=proc)
    try:
        seen = False
        for tid in os.listdir(tasks):
            try:
                fd = os.open(f"{tid}/status", os.O_RDONLY, dir_fd=tasks)
                with os.fdopen(fd, "rb") as status:
                    masks = [line.split(b":", 1)[1].strip() for line in status if line.startswith(b"Cpus_allowed:")]
            except (FileNotFoundError, ProcessLookupError):
                continue  # A helper can exit between enumeration and the status read.
            require(len(masks) == 1 and re.fullmatch(rb"[0-9a-fA-F]{1,8}(,[0-9a-fA-F]{8})*", masks[0]),
                    ("invalid server thread affinity", tid))
            bits = int(masks[0].replace(b",", b""), 16)
            require(bits and not bits & ~allowed, ("server thread affinity changed", tid, masks[0]))
            seen |= tid == leader
        require(seen, "server leader unavailable for affinity check")
    finally:
        os.close(tasks)


@contextmanager
def placement(launcher, exe, cpus):
    with server_process(launcher, exe) as (proc, leader):
        check_affinity(proc, leader, cpus)
        yield
        check_affinity(proc, leader, cpus)


@contextmanager
def server(measure, exe, cpus, result, observe=None):
    cmd = ["taskset", "-c", cpu_list(cpus), measure, str(os.getpid()), exe, str(len(cpus))]
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    try:
        port = port_line(proc.stdout)
        with (nullcontext() if observe is None else observe(proc.pid)):
            yield port
        proc.terminate()
        out = proc.communicate(timeout=5)[0].split()
        require(proc.returncode == 0 and len(out) == len(RSS) + 1 and out[0] == b"RSS_KIB", (proc.returncode, out))
        for key, value in zip(RSS, out[1:], strict=True):
            kib = int(value)
            require(kib >= 0, (key, kib))
            result[key] = kib or None
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()


def validate(measure, exe, cpus, cases):
    with server(measure, exe, cpus, {}) as port:
        fixed = contract(port, qq_checks=exe.name == "qq")
    with server(measure, exe, cpus, {}) as port:
        exact = check_workloads(port, cases)
    return sha256(bytes.fromhex(fixed) + bytes.fromhex(exact)).hexdigest()


def window_bounds(spec):
    require(isinstance(spec, list) and len(spec) == 2 and all(type(ms) is int for ms in spec)
            and 0 < spec[0] < spec[1], "expected increasing positive window bounds in milliseconds")
    return tuple(ms * 1_000_000 for ms in spec)


def client_time(raw):
    value = float(raw)
    if value == 0:
        return 0.0, 0
    require(0 <= value <= CLIENT_TIMEOUT_SECONDS, "request time outside the load timeout")
    ns = round(value * 1_000_000_000)
    # oha adds the fractional second to the whole seconds. A decimal
    # in whole nanoseconds can round differently. Give both one identity.
    seconds, rem = divmod(ns, 1_000_000_000)
    native = seconds + rem / 1_000_000_000
    require(value == native or value == ns / 1_000_000_000, "expected whole nanoseconds")
    return native, ns


def verify_connections(intervals, connections):
    intervals.sort(key=itemgetter(0))
    active = []
    opened = 0
    for start, end, dial in intervals:
        # A connection becomes available when its previous response is complete.
        while active and active[0] <= start:
            heappop(active)
        opened += dial
        heappush(active, end)
        require(len(active) <= connections, "too many overlapping requests")
        require(len(active) <= opened, "no idle connection for a request without a dial")
    return max(active)


class EstablishedWindow:
    def __init__(self, spec, connections, requests):
        self.first, self.stop = window_bounds(spec)
        require(requests > connections, "window requires more requests than connections")
        self.limit = connections + 1
        self.latest_finishes = []
        self.last_connecting_reply = 0
        self.latest_selected_reply = self.stop
        self.latencies = []
        self.completions = 0

    def add(self, t, duration, dial):
        end = t + duration
        if dial:
            self.last_connecting_reply = max(self.last_connecting_reply, end)
        if self.first <= t < self.stop:
            self.latencies.append(duration)
            self.latest_selected_reply = max(self.latest_selected_reply, end)
        if self.first <= end < self.stop:
            self.completions += 1
        if len(self.latest_finishes) < self.limit:
            heappush(self.latest_finishes, end)
        elif end > self.latest_finishes[0]:
            heapreplace(self.latest_finishes, end)

    def result(self):
        require(self.last_connecting_reply < self.first, "a connecting reply overlaps the measurement window")
        # Each load task owns at most one request at a time. The smallest
        # retained time is completion N - C, the earliest possible drain bound.
        require(self.latest_selected_reply < self.latest_finishes[0], "measurement window could overlap drain")
        starts = len(self.latencies)
        require(starts and self.completions, "empty measurement window")
        p999 = None
        if starts >= WINDOW_MIN_STARTS:
            self.latencies.sort()
            p999 = self.latencies[starts * PERCENTILES["p99.9"] // 10_000] / 1_000
        return dict(starts=starts, completions=self.completions,
                    rps=self.completions * 1_000_000_000 / (self.stop - self.first), p999_us=p999)


def first_reply_stats(requests, last_reply_ns, cutoff_us):
    remaining = []
    tail = connecting = 0
    for (start, _, dial), duration in requests:
        if duration * 1e6 >= cutoff_us:
            tail += 1
            connecting += dial
        if start >= last_reply_ns:
            remaining.append(duration)
    # Require at least ten observations in the upper 0.1% of the retained requests.
    count = len(remaining)
    p999 = None
    if count >= MIN_AFTER_FIRST_REPLIES:
        remaining.sort()
        p999 = remaining[count * PERCENTILES["p99.9"] // 10_000] * 1e6
    return {AFTER_FIRST_REPLIES: p999, "p999_requests": tail, "p999_with_setup": connecting}


def metrics(data, connections, requests, expected, *, window_ms=None, after_first_replies=False, wall_ns=None):
    lines = data.splitlines()
    require(len(lines) == requests + 1 and lines[0] == HEADER, ("oha CSV", len(lines), requests))
    total = dials = 0
    last_dial_ns = last_reply_ns = 0
    end = max_dial = 0
    start = math.inf
    latencies, intervals, records = [], [], []
    sizes = [0] * (expected.maximum - expected.minimum + 1)
    ready, first_bytes = [[] for _ in sizes], [[] for _ in sizes]
    window = EstablishedWindow(window_ms, connections, requests) if window_ms is not None else None
    for line in lines[1:]:
        t, dns, dial, delay, elapsed, size, status = line.split(b",")
        times = map(client_time, (t, dns, dial, delay, elapsed))
        (t, start_ns), (dns, _), (dial, dial_ns), (delay, delay_ns), (elapsed, duration_ns) = times
        require(dns <= dial <= delay <= elapsed and duration_ns > 0, line)
        require(start_ns + duration_ns <= CLIENT_TIMEOUT_SECONDS * 1_000_000_000,
                "request time exceeds the load timeout")
        size = int(size)
        require(status == b"200" and size > 0, line)
        require(expected.minimum <= size <= expected.maximum, ("impossible reply length", size, expected))
        # Compare parsed requests independently of CSV formatting, signed zero and completion order.
        records.append((start_ns, pack(">5dQ", t, dns, dial, delay, elapsed, size)))
        sizes[size - expected.minimum] += 1
        finish = start_ns + duration_ns
        # Both updates occur after connection setup and before oha receives the first body byte.
        can_send, received = start_ns + dial_ns, start_ns + delay_ns
        ready[size - expected.minimum].append(can_send)
        first_bytes[size - expected.minimum].append(received)
        intervals.append((start_ns, finish, bool(dial_ns)))
        total += size
        start = min(start, t)
        end = max(end, t + elapsed)
        if dial_ns:
            dials += 1
            last_dial_ns = max(last_dial_ns, can_send)
            max_dial = max(max_dial, dial)
            last_reply_ns = max(last_reply_ns, start_ns + duration_ns)
        latencies.append(elapsed)
        if window is not None:
            window.add(start_ns, duration_ns, dial_ns)
    del lines
    require(dials == connections, ("TCP dials", dials, connections))
    require(total == expected.total, ("response bytes", total, expected.total))
    if expected.even is not None:
        low, high = expected.even
        even = sum(sizes[expected.minimum % 2::2])
        require(low <= even <= high, ("impossible reply size parity", even, low, high))
    cumulative = shortfall = 0
    counts = zip(sizes[:-1], expected.cumulative, strict=True)
    for size, (frequency, (low, high, least, most)) in enumerate(counts, expected.minimum):
        cumulative += frequency
        shortfall += cumulative  # Total bytes needed to bring shorter replies up to size + 1.
        require(low <= cumulative <= high, ("impossible reply size frequencies", size, cumulative, low, high))
        require(least <= shortfall <= most, ("impossible reply size totals", size, shortfall, least, most))
    if after_first_replies:
        # The checks below sort both lists independently. Preserve the original pairs for the optional report.
        recorded = zip(intervals.copy(), latencies.copy(), strict=True)
    last = verify_connections(intervals, connections)
    if expected.pairs and expected.minimum < expected.maximum:
        expected.check_order(ready, first_bytes)
        expected.check_order(first_bytes, ready, reverse=True)
    # Request starts are relative to the load client, including time before its first request.
    if wall_ns is not None:
        require(last <= wall_ns, "last reply exceeds the measured load time")
    span = end - start
    avg = math.fsum(latencies) / span
    require(0 < avg <= connections + 0.001, ("average requests in flight", avg))
    latencies.sort()
    # Match oha's zero-based order statistics on the complete sample.
    us = {k: latencies[n * requests // 10_000] * 1e6 for k, n in PERCENTILES.items()}
    # verify_connections sorted the starts. Include requests at the exact nanosecond of each cutoff.
    after = requests - bisect_left(intervals, last_reply_ns, key=itemgetter(0))
    after_dial = requests - bisect_left(intervals, last_dial_ns, key=itemgetter(0))
    records.sort()
    # Keep absolute starts for replay. A constant offset cannot turn one trace into two samples.
    trace, relative = sha256(), sha256()
    for stamp, record in records:
        trace.update(record)
        relative.update(pack(">Q", stamp - intervals[0][0]) + record[8:])
    result = dict(requests=requests, response_bytes=total, connections=dials, latency_us=us,
                  after_first_wave=after, first_wave_ms=(last_reply_ns - intervals[0][0]) / 1_000_000,
                  avg_inflight=avg, startup_fraction=1 - after / requests,
                  rps=requests / span, span_s=span, max_dial_ms=max_dial * 1000,
                  after_last_dial=after_dial, csv_sha256=sha256(data).hexdigest(),
                  trace_sha256=trace.hexdigest(), relative_trace_sha256=relative.hexdigest())
    if after_first_replies:
        result["first_replies"] = first_reply_stats(recorded, last_reply_ns, us["p99.9"])
    if window is not None:
        result["established_window"] = window.result()
    return result


def run_client(cmd):
    # The server is still live. Only the synchronous load command is reaped here.
    require(resource is not None, "load client CPU accounting requires POSIX resource")
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic_ns()
    output = subprocess.check_output(cmd, timeout=CLIENT_TIMEOUT_SECONDS)
    wall = time.monotonic_ns() - start
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return output, dict(wall_ns=wall, user_us=round((after.ru_utime - before.ru_utime) * 1e6),
                        system_us=round((after.ru_stime - before.ru_stime) * 1e6))


def verify_client_usage(row):
    data = row.get("client_usage")
    require(isinstance(data, dict) and set(data) == set(CLIENT_USAGE)
            and all(type(data[key]) is int and data[key] >= 0 for key in CLIENT_USAGE)
            and data["wall_ns"] >= round(row["span_s"] * 1e9) > 0, "invalid load client usage")
    # Each delta between truncated getrusage readings can overstate CPU time by less than one microsecond.
    cpu_ns = (data["user_us"] + data["system_us"]) * 1000
    require(0 < cpu_ns < data["wall_ns"] * len(row["load_cpus"]) + 2000, "invalid load client usage")
    return data


def inputs(out, r):
    return out / f"bodies-{r:02d}.jsonl"


def raw_file(out, index):
    return out / f"{index:04d}.csv.gz"


def retain_unrecorded(raw):
    captures = [path for path in (raw, raw.with_suffix(".pending")) if path.exists()]
    if captures:
        history = raw.parent / "unrecorded"
        history.mkdir(exist_ok=True)
        folder = Path(mkdtemp(prefix=raw.name.removesuffix(".csv.gz") + ".", dir=history))
        for path in captures:
            path.rename(folder / path.name)


def batch_files(out, cfg, hashes):
    expected = {raw_file(out, i): value for i, value in enumerate(hashes)}
    require(set(out.glob("*.csv.gz")) == expected.keys(), "raw CSV set changed")
    require(len(cfg["inputs"]) == cfg["rounds"], "wrong number of round inputs")
    expected.update((inputs(out, i), value) for i, value in enumerate(cfg["inputs"]))
    return expected


def sample(measure, exe, cpus, oha, load_cpus, load_workers, tasks, inputs, connections, requests, raw,
           *, window_ms=None, observe=None, observe_client=None):
    result = dict(server_cpus=cpus, load_cpus=load_cpus)
    window = nullcontext()

    @contextmanager
    def watch(launcher):
        nonlocal window
        window = placement(launcher, exe, cpus)
        with (nullcontext() if observe is None else observe(launcher)):
            yield

    body = ["-Z", inputs] if len(tasks) > 1 else ["-d", usage(*tasks[0]).decode("ascii")]
    output = failure = None
    try:
        with server(measure, exe, cpus, result, watch) as port:
            probe(port, tasks)
            cmd = ["taskset", "-c", cpu_list(load_cpus), oha, "--worker-threads", str(load_workers),
                   "--no-tui", "--no-color", "--http-version", "1.1", "--redirect", "0", "--output-format", "csv",
                   "-c", str(connections), "-n", str(requests), "-m", "POST", "-T", "application/json",
                   *body, f"http://127.0.0.1:{port}/usage"]
            with window, (nullcontext() if observe_client is None else observe_client(result)):
                try:
                    output, result["client_usage"] = run_client(cmd)
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                    output = exc.output or None
                    raise
            hits = probe(port, tasks, requests)
    except BaseException as exc:
        failure = exc
        raise
    finally:
        # Keep any CSV bytes the client returned, including partial output on failure.
        if output is not None:
            try:
                compressed = gzip.compress(output, compresslevel=1, mtime=0)
                Path(raw).write_bytes(compressed)
            except Exception as exc:
                if failure is None:
                    raise
                failure.add_note(f"could not save client CSV to {raw}: {exc}")
    result["hits"] = hits
    expected = response_sizes(tasks, hits, requests)
    result.update(metrics(output, connections, requests, expected, window_ms=window_ms,
                          wall_ns=result["client_usage"]["wall_ns"]))
    result["raw_sha256"] = sha256(compressed).hexdigest()
    return result
