"""Replay a completed HTTP comparison without importing its runner."""

import csv
import argparse
from bisect import bisect_left
from collections import deque
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path
import random
import shutil

HERE = Path(__file__).resolve().parent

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
    return json.loads(path.read_bytes())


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


def digit_sum(start, step, count):
    total = count
    power = 10
    final = start + count * step
    while power <= final:
        first = max(1, (power - start + step - 1) // step)
        total += max(0, count - first + 1)
        power *= 10
    return total


def expected_bytes(tasks, hits, requests):
    require(len(tasks) == len(hits) and sum(hits) == requests, "pair frequencies")
    total = 0
    for (account, region, units), count in zip(tasks, hits):
        require(type(count) is int and count > 0, "invalid pair count")
        fixed = len(f'{{"account":{account},"region":{region},"account_units":0,"region_units":0}}') - 2
        total += count * fixed + digit_sum(23, units, count) + digit_sum(89, units, count)
    return total


def window_bounds(ms):
    require(isinstance(ms, list) and len(ms) == 2 and all(type(x) is int for x in ms)
            and 0 < ms[0] < ms[1], "invalid established window bounds")
    return tuple(x * 1_000_000 for x in ms)


def verify_window(path, row, times, bounds):
    first, stop = bounds
    connections = row["connections"]
    require(len(times) > connections, (path, "established window needs requests beyond the connecting replies"))
    require(all(end < first for _, end, connected in times if connected),
            (path, "connecting reply overlaps established window"))
    replies = sorted(end for _, end, _ in times)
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
    times = []
    compressed = path.read_bytes()
    require(sha256(compressed).hexdigest() == row["raw_sha256"], (path, "gzip hash"))
    raw = gzip.decompress(compressed)
    require(sha256(raw).hexdigest() == row["csv_sha256"], (path, "CSV hash"))
    lines = list(csv.reader(raw.decode("ascii").splitlines()))
    require(len(lines) == row["requests"] + 1 and lines[0] == HEADER, (path, "CSV shape"))
    starts = []
    durations = []
    dials = []
    total = 0
    last_dial = 0.0
    last_first = 0.0
    end = 0.0
    start = math.inf
    for values in lines[1:]:
        require(len(values) == 7, (path, "CSV fields"))
        t, dns, dial, delay, elapsed = (float(values[i]) for i in range(5))
        size = int(values[5])
        require(0 <= t and 0 <= dns <= dial <= delay <= elapsed and elapsed > 0,
                (path, values))
        require(values[6] == "200" and size > 0, (path, "response"))
        require(math.isfinite(t + elapsed), (path, "finite timing"))
        if bounds is not None:
            require(t + elapsed <= 120, (path, "request time exceeds the load timeout"))
            start_ns = round(t * 1_000_000_000)
            end_ns = start_ns + round(elapsed * 1_000_000_000)
            times.append((start_ns, end_ns, bool(dial)))
        starts.append(t)
        durations.append(elapsed)
        total += size
        start = min(start, t)
        end = max(end, t + elapsed)
        if dial:
            dials.append(dial)
            last_dial = max(last_dial, t + dial)
            last_first = max(last_first, t + elapsed)
    expected = expected_bytes(tasks, row["hits"], row["requests"])
    require(total == expected == row["response_bytes"], (path, "body bytes"))
    require(len(dials) == row["connections"], (path, "dials"))
    span = end - start
    require(row["span_s"] == span and row["rps"] == row["requests"] / span,
            (path, "span"))
    require(row["max_dial_ms"] == max(dials) * 1000, (path, "dial"))
    require(row["first_wave_ms"] == (last_first - start) * 1000, (path, "wave"))
    after = sum(t >= last_first for t in starts)
    require(row["after_first_wave"] == after, (path, "wave count"))
    require(row["startup_fraction"] == 1 - after / len(starts), (path, "startup fraction"))
    require(row["after_last_dial"] == sum(t >= last_dial for t in starts), (path, "dial count"))
    active = math.fsum(durations) / span
    require(row["avg_inflight"] == active and 0 < active <= row["connections"] + 0.001, (path, "in flight"))
    durations.sort()
    expected_quantiles = {key: durations[rank * row["requests"] // 10000] * 1e6
                          for key, rank in PERCENTILES.items()}
    require(row["latency_us"] == expected_quantiles, (path, "quantiles"))
    if bounds is not None:
        verify_window(path, row, times, bounds)


def verify_qq_receipt(build, manifest):
    receipt_path = build / "qq.json"
    tool = manifest["tools"]["qq"]
    arm = manifest["arms"]["qq"]
    require(arm["label"] == "qq" and arm["build"][1:3] == ["build", "--release"], "qq command")
    require(digest(receipt_path) == arm["receipt_sha256"], "qq receipt hash")
    receipt = read(receipt_path)
    require(receipt["schema"] == 1 and "qq " + receipt["compiler"] == tool["version"], "qq version")
    require(receipt["source_sha256"] == tool["source_sha256"], "qq source hash")
    exe = build / "qq.unstripped"
    require(receipt["artifact_sha256"] == digest(exe) and receipt["artifact_bytes"] == exe.stat().st_size,
            "qq artifact")
    require(receipt["release"] is True and receipt["target"] == "native", "qq release")


def verify_reference_receipts(build, arms):
    reused = {name: arm for name, arm in arms.items() if "reference_build" in arm}
    if reused:
        data = (build / "reference-build.json").read_bytes()
        reference = json.loads(data)["arms"]
        manifest_hash = sha256(data).hexdigest()
        for name, arm in reused.items():
            require(name != "qq" and arm["reference_build"]["manifest_sha256"] == manifest_hash,
                    (name, "reference manifest hash"))
            require(all(arm[k] == reference[name][k] for k in ("files", "binary_sha256", "stripped_bytes")),
                    (name, "reference inputs and executable"))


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
    require(settings["hardware"]["server_cpus"] == args.server_cpus, "server CPUs")
    require(settings["hardware"]["load_cpus"] == args.load_cpus, "load CPUs")
    siblings = settings["hardware"]["siblings"]
    require(len(siblings) == len(set(siblings)) == len(cpus), "physical cores")
    oha = Path(shutil.which(args.oha) or args.oha).absolute()
    require(oha.is_file() and settings["oha"]["sha256"] == digest(oha), "oha")
    for field in ("root_unsafe_blocks", "root_uses_mem", "root_extern", "ownership_errors", "possible_leaks",
                  "disproved"):
        count = manifest["tools"]["qq"]["safety"][field]
        require(type(count) is int and count == 0, field)
    for path, expected in manifest["harness"].items():
        require(digest(HERE / path) == expected, (path, "harness"))
    for name, arm in manifest["arms"].items():
        require(digest(build / name) == arm["binary_sha256"], (name, "binary"))
        for path, expected in arm["files"].items():
            require(digest(HERE / path) == expected, (name, path))
    controls = read(out / "controls.json")
    require(set(controls) == {f"{name}-{n}" for name in names for n in workers}, "controls")
    require(len(set(controls.values())) == 1, "control values")
    rounds = [workload(i, args.profile) for i in range(settings["rounds"])]
    require(len(settings["inputs"]) == len(rounds), "input count")
    for index, tasks in enumerate(rounds):
        path = out / f"bodies-{index:02d}.jsonl"
        payload = path.read_bytes()
        require(sha256(payload).hexdigest() == settings["inputs"][index], (path, "input"))
        verify_payload(payload, tasks, args.profile)
    records = [json.loads(line) for line in (out / "samples.ndjson").read_text().splitlines()]
    jobs = list(schedule(names, settings["rounds"], workers, connections))
    per_round = len(connections) * len(workers) * len(names)
    require(len(records) == len(jobs) == complete["count"] == per_round * settings["rounds"], "sample count")
    require([row["id"] for row in records] == jobs, "schedule")
    for index, row in enumerate(records):
        iteration, c, n, name = jobs[index]
        require(row["binary_sha256"] == manifest["arms"][name]["binary_sha256"], (index, "binary"))
        require(row["input_sha256"] == settings["inputs"][iteration], (index, "input digest"))
        require(row["server_cpus"] == args.server_cpus[:n] and row["load_cpus"] == args.load_cpus,
                (index, "CPU sets"))
        require(row["connections"] == c and row["requests"] == settings["requests"],
                (index, "load"))
        for field in ("vmhwm_kib", "peak_kib", "end_kib"):
            reading = row[field]
            require(reading is None or (type(reading) is int and reading > 0), (index, field))
        replay_csv(out / f"{index:04d}.csv.gz", row, rounds[iteration], window_ms=window)
        if (index + 1) % per_round == 0:
            print(index + 1, "of", len(records), "independently replayed", flush=True)
    require({path.name for path in out.glob("*.csv.gz")} == {f"{i:04d}.csv.gz" for i in range(len(records))},
            "raw files")
    print("Verified", len(records), "rows and", len(records) * settings["requests"], "HTTP replies")


if __name__ == "__main__":
    main()
