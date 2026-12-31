"""Replay a completed HTTP comparison without importing its runner."""

import csv
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, deque
import gzip
from hashlib import sha256
import math
from operator import itemgetter
from pathlib import Path
import random
import re
import shutil
from struct import pack
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from apps.flagship import parse_build_json, rss_page_size, valid_rss
from apps.http.qq_release import verify_build_receipt
from apps.http.sibling_activity import topology

ARMS = ["qq", "hyper", "nethttp", "fasthttp", "c", "blood"]
CONNECTIONS = [64, 512, 4096]
PERCENTILES = {"p50": 5000, "p99": 9900, "p99.9": 9990, "p99.99": 9999}
HEADER = ["request-start", "DNS", "DNS+dialup", "Response-delay", "request-duration", "bytes", "status"]
COMPACT_BODY = b'{"account":%(a)d,"region":%(r)d,"units":%(u)d}'
VARIED_BODIES = (
    COMPACT_BODY,
    b'{"units": %(u)d, "region": %(r)d, "account": %(a)d}',
    b'{"account":%(a)d,"region":%(r)d,"units":%(u)d,"source":"caf\xc3\xa9"}',
    b'{"region":%(r)d,"units":%(u)d,"meta":{"channel":"batch","verified":false},"account":%(a)d}',
)


def fail(note):
    raise ValueError(note)


def require(test, note):
    if not test:
        fail(note)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def read(path):
    return parse_build_json(path.read_bytes())


def verify_topology(hardware, server_cpus, load_cpus):
    require(hardware["server_cpus"] == server_cpus, "server CPUs")
    require(hardware["load_cpus"] == load_cpus, "load CPUs")
    topology(hardware)


def workload(round_index, profile):
    if profile == "hot":
        return [(1 + 13 * round_index % 64, 1 + (37 * round_index + 7) % 64, 19 + 47 * round_index % 997)]
    return [(10 + (13 * i + 5 * round_index) % 54,
             10 + (17 * i + 37 * round_index + 7) % 54,
             100 + (13 * i + 47 * round_index) % 900)
            for i in range(54)]


def verify_payload(payload, tasks, profile):
    forms = VARIED_BODIES if profile == "varied" else (COMPACT_BODY,)
    expected = b"".join(forms[i % len(forms)] % {b"a": a, b"r": r, b"u": u} + b"\n"
                        for i, (a, r, u) in enumerate(tasks))
    require(payload == expected, f"{profile} request bodies changed")


def schedule(names, rounds, workers, connections=CONNECTIONS):
    rng = random.Random(20261224)
    cells = [(c, w) for c in connections for w in workers]
    orders = {cell: rng.sample(names, len(names)) for cell in cells}
    for iteration in range(rounds):
        rng.shuffle(cells)
        for c, n in cells:
            ring = deque(orders[(c, n)])
            ring.rotate(-iteration)
            row = []
            while ring:
                row.append(ring.popleft() if len(row) % 2 == 0 else ring.pop())
            if len(row) % 2 and iteration // len(row) % 2:
                row.reverse()
            for name in row:
                yield [iteration, c, n, name]


def digit_changes(start, step, count):
    """Return zero-based indices where the next increment adds a digit."""
    power = 10
    while power <= start + count * step:
        index = (power - 1 - start) // step
        if index > 0:
            yield index
        power *= 10


def expected_sizes(tasks, hits, requests):
    require(len(tasks) == len(hits) > 0 and sum(hits) == requests, "pair frequencies")
    aligned, opposite, pairs = Counter(), Counter(), []
    for (account, region, units), count in zip(tasks, hits):
        require(type(count) is int and count > 0, "invalid pair count")
        fixed = len(f'{{"account":{account},"region":{region},"account_units":0,"region_units":0}}') - 2
        # Pair the sorted counter widths in both orders. Visit only ranks where a width changes.
        cuts = {0, count, *digit_changes(23, units, count)}
        for i in digit_changes(89, units, count):
            cuts.update((i, count - i))
        accounts, regions = Counter(), Counter()
        left = 0
        for right in sorted(cuts - {0}):
            width = fixed + len(str(23 + (left + 1) * units))
            region_width = len(str(89 + (left + 1) * units))
            accounts[width] += right - left
            regions[region_width] += right - left
            aligned[width + region_width] += right - left
            opposite[width + len(str(89 + (count - left) * units))] += right - left
            left = right
        pairs.append((accounts, regions))
    return aligned, opposite, pairs


def matching(accounts, regions, cutoff, *, shorter):
    """Maximum number of pairs strictly below the cutoff, or at least as large."""
    # Start with the most constrained account width. Each subsequent width can
    # use every unpaired region already eligible, plus any that now fit.
    remaining = sorted(regions.items(), reverse=shorter)
    available = matched = 0
    for width, count in sorted(accounts.items(), reverse=shorter):
        while remaining and (width + remaining[-1][0] < cutoff) == shorter:
            available += remaining.pop()[1]
        used = min(count, available)
        matched += used
        available -= used
    return matched


def parity_counts(counts):
    even = sum(n for size, n in counts.items() if size % 2 == 0)
    return even, counts.total() - even


def verify_sizes(path, sizes, aligned, opposite, pairs):
    # Account widths include the fixed bytes. Match equal or opposite parities within each task.
    max_even = max_odd = 0
    for accounts, regions in pairs:
        a, b = parity_counts(accounts)
        c, d = parity_counts(regions)
        max_even += min(a, c) + min(b, d)
        max_odd += min(a, d) + min(b, c)
    even, odd = parity_counts(sizes)
    require(even <= max_even and odd <= max_odd, (path, "impossible reply size parity"))

    # At any cutoff, matching small counters together maximizes the total shortfall.
    # Pairing the smallest with the largest minimizes it, even if all updates overlap.
    for cutoff in range(min(aligned) + 1, max(aligned) + 1):
        def shortfall(counts):
            return sum(n * max(0, cutoff - size) for size, n in counts.items())

        # Counter updates can interleave within each task but cannot cross tasks.
        low = aligned.total() - sum(matching(a, r, cutoff, shorter=False) for a, r in pairs)
        high = sum(matching(a, r, cutoff, shorter=True) for a, r in pairs)
        below = sum(n for size, n in sizes.items() if size < cutoff)
        require(low <= below <= high, (path, "impossible reply size frequencies", cutoff))
        require(shortfall(opposite) <= shortfall(sizes) <= shortfall(aligned),
                (path, "impossible reply size totals", cutoff))


def verify_order(path, pairs, updates):
    def widths(side, reverse):
        # Collect the first rank for each possible width in the requested order.
        choose = min if reverse else max
        changes = {}
        for pair in pairs:
            rank = 0
            for width, count in sorted(pair[side].items(), reverse=reverse):
                changes[rank] = choose(changes.get(rank, width), width)
                rank += count
        value = changes[0]
        for i in range(len(updates)):
            value = choose(value, changes.get(i, value))
            yield value

    starts = sorted((start, size) for size, start, _ in updates)
    ends = sorted((end, size) for size, _, end in updates)
    for reverse in (False, True):
        # At each change of width, bound the total excess bytes above that width.
        # Negating lengths gives the matching shortfall check from the other end.
        sign = -1 if reverse else 1
        limits, cuts = [0], {}
        for account, region in zip(widths(0, reverse), widths(1, reverse), strict=True):
            width = sign * (account + region)
            cuts.setdefault(width, len(limits) - 1)
            limits.append(limits[-1] + width)
        ready = [-end for end, _ in reversed(ends)] if reverse else [start for start, _ in starts]
        if not reverse:
            # A strictly earlier, larger reply must use a different pair of counters.
            first = {}
            for end, size in ends:
                first.setdefault(size, end)
            cost = {s: 1 + min(i for w, i in cuts.items() if w >= s) for s in first}
            for size, start, end in updates:
                other = max((cost[s] for s, t in first.items() if s > size and t < start), default=0)
                if other:
                    require(len(pairs) > 1 and cost[size] + other <= bisect_right(ready, end),
                            (path, "impossible reply size decrease", size))
        replies = ((-start, size) for start, size in reversed(starts)) if reverse else ends
        excess = Counter()
        for time, size in replies:
            available = bisect_right(ready, time)
            for width, first in cuts.items():
                if sign * size <= width:
                    break
                excess[width] += sign * size - width
                start = min(first, available)
                limit = limits[available] - limits[start] - width * (available - start)
                require(excess[width] <= limit, (path, "impossible reply size for request times", size, width))


def window_bounds(ms):
    require(isinstance(ms, list) and len(ms) == 2 and all(type(x) is int for x in ms)
            and 0 < ms[0] < ms[1], "invalid established window bounds")
    return tuple(x * 1_000_000 for x in ms)


def verify_connections(path, times, connections):
    replies = sorted(end for _, end, _ in times)
    opened = finished = 0
    times.sort(key=itemgetter(0))
    for started, (start, _, connected) in enumerate(times, 1):
        # A reply at this timestamp frees its connection before any new start.
        while finished < started and replies[finished] <= start:
            finished += 1
        opened += connected
        active = started - finished
        require(active <= connections, (path, "too many overlapping requests"))
        require(active <= opened, (path, "no idle connection for a request without a dial"))
    return replies


def verify_window(path, row, times, replies, bounds):
    first, stop = bounds
    connections = row["connections"]
    require(len(times) > connections, (path, "established window needs requests beyond the connecting replies"))
    require(all(end < first for _, end, connected in times if connected),
            (path, "connecting reply overlaps established window"))
    selected = [(start, end) for start, end, _ in times if first <= start < stop]
    last = max((end for _, end in selected), default=stop)
    require(max(last, stop) < replies[-connections - 1], (path, "established window could overlap drain"))
    starts = len(selected)
    completions = bisect_left(replies, stop) - bisect_left(replies, first)
    require(starts > 0 and completions > 0, (path, "empty established window"))
    tail = None
    if starts >= 10_000:
        latencies = sorted(end - start for start, end in selected)
        tail = latencies[starts * PERCENTILES["p99.9"] // 10_000] / 1000
    expected = dict(starts=starts, completions=completions,
                    rps=completions * 1_000_000_000 / (stop - first), p999_us=tail)
    saved = row["established_window"]
    require(type(saved) is dict and saved == expected and all(type(saved[k]) is type(v) for k, v in expected.items()),
            (path, "established window metrics changed"))


def replay_csv(path, row, tasks, *, window_ms=None):
    require(("established_window" in row) == (window_ms is not None), (path, "window setting changed"))
    bounds = window_bounds(window_ms) if window_ms is not None else None
    aligned, opposite, pairs = expected_sizes(tasks, row["hits"], row["requests"])
    minimum, maximum = min(aligned), max(aligned)
    expected = sum(size * n for size, n in aligned.items())
    sizes = Counter()
    updates, times = [], []
    compressed = path.read_bytes()
    require(sha256(compressed).hexdigest() == row["raw_sha256"], (path, "gzip hash"))
    raw = gzip.decompress(compressed)
    require(sha256(raw).hexdigest() == row["csv_sha256"], (path, "CSV hash"))
    lines = csv.reader(raw.decode("ascii").splitlines())
    require(next(lines, None) == HEADER, (path, "CSV shape"))
    requests, durations, dials = [], [], []
    total = last_dial_ns = 0
    start, end = math.inf, 0.0
    for values in lines:
        require(len(values) == 7, (path, "CSV fields"))
        observed = list(map(float, values[:5]))
        require(all(0 <= v <= 120 for v in observed), (path, "request time outside the load timeout"))
        nanos = [round(v * 1_000_000_000) for v in observed]
        # Reconstruct Duration::as_secs_f64, including its separate fractional conversion.
        seconds = [n // 1_000_000_000 + n % 1_000_000_000 / 1_000_000_000 for n in nanos]
        for v, n, s in zip(observed, nanos, seconds, strict=True):
            require(v == s or v == n / 1_000_000_000, (path, "expected whole nanoseconds", v))
        start_ns, dns_ns, dial_ns, delay_ns, duration_ns = nanos
        t, _, dial, _, elapsed = seconds
        size = int(values[5])
        require(dns_ns <= dial_ns <= delay_ns <= duration_ns and duration_ns > 0, (path, values))
        require(values[6] == "200" and size > 0, (path, "response"))
        require(minimum <= size <= maximum, (path, "impossible reply length", size, minimum, maximum))
        require(start_ns + duration_ns <= 120_000_000_000, (path, "request time exceeds the load timeout"))
        requests.append((start_ns, pack(">5dQ", *seconds, size)))
        updates.append((size, start_ns + dial_ns, start_ns + delay_ns))
        times.append((start_ns, start_ns + duration_ns, bool(dial_ns)))
        durations.append(elapsed)
        total += size
        sizes[size] += 1
        start = min(start, t)
        end = max(end, t + elapsed)
        if dial_ns:
            dials.append(dial)
            last_dial_ns = max(last_dial_ns, start_ns + dial_ns)
    require(len(requests) == row["requests"], (path, "CSV shape"))
    require(total == expected == row["response_bytes"], (path, "body bytes"))
    verify_sizes(path, sizes, aligned, opposite, pairs)
    require(len(dials) == row["connections"], (path, "dials"))
    replies = verify_connections(path, times, row["connections"])
    verify_order(path, pairs, updates)
    span = end - start
    if "client_usage" in row:
        usage = row["client_usage"]
        require(isinstance(usage, dict) and usage.keys() == {"wall_ns", "user_us", "system_us"}
                and all(type(n) is int and n >= 0 for n in usage.values())
                and usage["wall_ns"] >= round(span * 1e9) > 0
                and 0 < (usage["user_us"] + usage["system_us"]) * 1000
                < usage["wall_ns"] * len(row["load_cpus"]) + 2000,
                (path, "invalid load client usage"))
        require(replies[-1] <= usage["wall_ns"], (path, "last reply exceeds client time"))
    require(row["span_s"] == span and row["rps"] == row["requests"] / span,
            (path, "span"))
    require(row["max_dial_ms"] == max(dials) * 1000, (path, "dial"))
    last_reply_ns = max(end for _, end, connected in times if connected)
    first_start_ns = min(t for t, _, _ in times)
    require(row["first_wave_ms"] == (last_reply_ns - first_start_ns) / 1_000_000, (path, "wave"))
    after = sum(t >= last_reply_ns for t, _, _ in times)
    require(row["after_first_wave"] == after, (path, "wave count"))
    require(row["startup_fraction"] == 1 - after / len(times), (path, "startup fraction"))
    require(row["after_last_dial"] == sum(t >= last_dial_ns for t, _, _ in times), (path, "dial count"))
    active = math.fsum(durations) / span
    require(row["avg_inflight"] == active and 0 < active <= row["connections"] + 0.001, (path, "in flight"))
    durations.sort()
    expected_quantiles = {key: durations[rank * row["requests"] // 10000] * 1e6
                          for key, rank in PERCENTILES.items()}
    require(row["latency_us"] == expected_quantiles, (path, "quantiles"))
    if bounds is not None:
        verify_window(path, row, times, replies, bounds)
    requests.sort()
    trace, relative = sha256(), sha256()
    for stamp, request in requests:
        trace.update(request)
        relative.update((stamp - first_start_ns).to_bytes(8, "big") + request[8:])
    for key, digest in (("trace_sha256", trace), ("relative_trace_sha256", relative)):
        require(key not in row or row[key] == digest.hexdigest(), (path, "request trace hash", key))
    return relative.hexdigest()


def verify_qq_receipt(build, manifest):
    arm = manifest["arms"]["qq"]
    require(arm["label"] == "qq", "qq label")
    verify_build_receipt(build, arm, manifest["tools"]["qq"])


def verify_reference_receipts(build, arms):
    def check_binaries(rows):
        for name, arm in rows.items():
            size = arm.get("stripped_bytes")
            require(type(size) is int and size > 0, (name, "invalid server size"))
        hashes = {arm["binary_sha256"] for arm in rows.values()}
        require(len(hashes) == len(rows), "duplicate server executable")

    check_binaries(arms)
    for name, arm in arms.items():
        binary = build / name
        require(binary.stat().st_size == arm["stripped_bytes"] and digest(binary) == arm["binary_sha256"],
                (name, "binary"))
    reused = {name: arm for name, arm in arms.items() if "reference_build" in arm}
    if reused:
        data = (build / "reference-build.json").read_bytes()
        reference = parse_build_json(data)["arms"]
        check_binaries(reference)
        manifest_hash = sha256(data).hexdigest()
        for name, arm in reused.items():
            require(name != "qq" and arm["reference_build"]["manifest_sha256"] == manifest_hash,
                    (name, "reference manifest hash"))
            require(all(arm[k] == reference[name][k] for k in ("files", "binary_sha256", "stripped_bytes")),
                    (name, "reference inputs and executable"))


def verify_controls(out, names, workers):
    controls = read(out / "controls.json")
    require(type(controls) is dict and set(controls) == {f"{name}-{n}" for name in names for n in workers}, "controls")
    require(all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) for value in controls.values()),
            "invalid control digest")
    require(len(set(controls.values())) == 1, "control values differ")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("build", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--oha", default="oha", help="the exact oha executable used for the run")
    parser.add_argument("--server-cpus", type=int, nargs="+", default=[28, 29])
    parser.add_argument("--load-cpus", type=int, nargs="+", default=[30, 31])
    parser.add_argument("--build-cpus", type=int, nargs="+", default=[28, 29])
    parser.add_argument("--connections", type=int, nargs="+", choices=CONNECTIONS,
                        help="expected connection counts for a selected grid")
    parser.add_argument("--workers", type=int, nargs="+", help="expected worker counts for a selected grid")
    parser.add_argument("--rounds", type=int, help="expected round count when different from the default")
    parser.add_argument("--profile", choices=("spread", "hot", "varied"), default="spread")
    args = parser.parse_args()
    build, out = args.build, args.out
    connections = sorted(args.connections) if args.connections is not None else CONNECTIONS
    max_workers = len(args.server_cpus)
    workers = sorted(args.workers) if args.workers is not None else list(range(1, max_workers + 1))
    require(len(connections) == len(set(connections)) and len(workers) == len(set(workers))
            and all(1 <= n <= max_workers for n in workers), "invalid grid")
    cpus = args.server_cpus + args.load_cpus
    require(len(cpus) == len(set(cpus)), "CPU overlap")
    settings = read(out / "settings.json")
    window = settings.get("window_ms")
    if "window_ms" in settings:
        window_bounds(window)
        require(settings["oha"]["version"] == "oha 1.17.0", "unverified established window client")
    manifest = read(build / "build.json")
    complete = read(out / "complete.json")
    names = list(manifest["arms"])
    require("qq" in names and set(names) <= set(ARMS), "servers")
    if args.rounds is None:
        # A full design uses every position equally and reverses the order for odd server counts.
        args.rounds = 9
        while len(names) > 1 and (args.rounds % len(names) or args.rounds % 2):
            args.rounds += 1
    require(type(settings["rounds"]) is int and settings["rounds"] == args.rounds >= 9, "settings")
    require(settings["profile"] == args.profile, "settings")
    require(settings["smoke"] is False and type(settings["requests"]) is int and settings["requests"] >= 100_000,
            "full batches")
    require(settings["connections"] == connections and settings["workers"] == workers
            and all(type(n) is int for n in (*settings["connections"], *settings["workers"])), "grid")
    require(settings["build"] == digest(build / "build.json"), "manifest hash")
    require(complete["settings"] == digest(out / "settings.json"), "settings seal")
    require(complete["controls"] == digest(out / "controls.json"), "control seal")
    require(complete["samples"] == digest(out / "samples.ndjson"), "sample seal")
    require(manifest["build_cpus"] == args.build_cpus, "build CPUs")
    require(digest(build / "measure") == manifest["launcher_sha256"], "launcher hash")
    verify_qq_receipt(build, manifest)
    verify_reference_receipts(build, manifest["arms"])
    verify_topology(settings["hardware"], args.server_cpus, args.load_cpus)
    page_size = rss_page_size(settings["hardware"])
    require(valid_rss(None, page_size), "invalid RSS page size")
    oha = Path(shutil.which(args.oha) or args.oha).absolute()
    require(oha.is_file() and settings["oha"]["sha256"] == digest(oha), "oha")
    for field in ("root_unsafe_blocks", "root_uses_mem", "root_extern", "ownership_errors", "possible_leaks",
                  "disproved"):
        count = manifest["tools"]["qq"]["safety"][field]
        require(type(count) is int and count == 0, field)
    for path, expected in manifest["harness"].items():
        require(digest(HERE / path) == expected, (path, "harness"))
    for name, arm in manifest["arms"].items():
        for path, expected in arm["files"].items():
            require(digest(HERE / path) == expected, (name, path))
    verify_controls(out, names, workers)
    rounds = [workload(i, args.profile) for i in range(settings["rounds"])]
    require(len(settings["inputs"]) == len(rounds), "input count")
    for index, tasks in enumerate(rounds):
        path = out / f"bodies-{index:02d}.jsonl"
        payload = path.read_bytes()
        require(sha256(payload).hexdigest() == settings["inputs"][index], (path, "input"))
        verify_payload(payload, tasks, args.profile)
    records = [parse_build_json(line) for line in (out / "samples.ndjson").read_text().splitlines()]
    jobs = list(schedule(names, settings["rounds"], workers, connections))
    per_round = len(connections) * len(workers) * len(names)
    require(len(records) == len(jobs) == complete["count"] == per_round * settings["rounds"], "sample count")
    require([row["id"] for row in records] == jobs, "schedule")
    seen = set()
    for index, row in enumerate(records):
        iteration, c, n, name = jobs[index]
        require(row["binary_sha256"] == manifest["arms"][name]["binary_sha256"], (index, "binary"))
        require(row["input_sha256"] == settings["inputs"][iteration], (index, "input digest"))
        require(row["server_cpus"] == args.server_cpus[:n] and row["load_cpus"] == args.load_cpus,
                (index, "CPU sets"))
        require(row["connections"] == c and row["requests"] == settings["requests"],
                (index, "load"))
        if "client_usage" in settings:
            require(settings["client_usage"] is True and "client_usage" in row,
                    (index, "missing client usage"))
        for field in ("vmhwm_kib", "peak_kib", "end_kib"):
            require(field in row and valid_rss(row[field], page_size, limit=1 << 63), (index, field))
        trace = replay_csv(out / f"{index:04d}.csv.gz", row, rounds[iteration], window_ms=window)
        require(trace not in seen, "repeated HTTP CSV")
        seen.add(trace)
        if (index + 1) % per_round == 0:
            print(index + 1, "of", len(records), "independently replayed", flush=True)
    require({path.name for path in out.glob("*.csv.gz")} == {f"{i:04d}.csv.gz" for i in range(len(records))},
            "raw files")
    print("Verified", len(records), "rows and", len(records) * settings["requests"], "HTTP replies")


if __name__ == "__main__":
    main()
