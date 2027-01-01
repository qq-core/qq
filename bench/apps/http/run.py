"""Run an interleaved Linux loopback pilot against a pinned set of binaries."""

import argparse
from collections import Counter
from datetime import datetime, timezone
from functools import partial
import gzip
from hashlib import sha256
import json
import mmap
import os
from pathlib import Path
import platform
import random
import resource
import shutil

from build import LABEL, digest, fingerprints, tool, verify_reference_receipts
from apps.flagship import (check_compiler, checkpoint, identity_json, parse_build_json, rss_page_size,
                           std_snapshot, valid_rss)
from apps.http import sibling_activity
from apps.http.build_inputs import HARNESS, server_files
from apps.http.qq_release import verify_build_receipt
from apps.interleave import round_cycle
from apps.runtime import capture_runtime
from check import PROFILES, bodies, is_sha256, require, response_sizes, workload
from load import (RSS, WINDOW_CLIENT, batch_files, inputs, metrics, raw_file, retain_unrecorded, sample,
                  validate, verify_client_usage, window_bounds)


CONNECTIONS = (64, 512, 4096)
RUNTIME_VARIABLES = ("RUST_MIN_STACK", "GODEBUG", "GOGC", "GOMAXPROCS", "GOMEMLIMIT")


def physical(cpu):
    topology = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
    return (topology / "thread_siblings_list").read_text().strip()


def governor(cpu):
    try:
        return Path(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_governor").read_text().strip()
    except OSError:
        return None


def hardware(server, client):
    cpus = server + client
    require(len(set(cpus)) == len(cpus) and set(cpus) <= os.sched_getaffinity(0), ("CPU affinity", cpus))
    hw = dict(server_cpus=server, load_cpus=client, siblings=[physical(cpu) for cpu in cpus])
    sibling_activity.topology(hw)
    model = next((s.split(":", 1)[1].strip() for s in Path("/proc/cpuinfo").read_text().splitlines()
                  if s.startswith("model name")), platform.machine())
    return dict(hw, model=model, kernel=platform.release(), pagesize=mmap.PAGESIZE,
                governors=[governor(cpu) for cpu in cpus],
                somaxconn=int(Path("/proc/sys/net/core/somaxconn").read_text()))


def check_batch_hardware(hw, *, pinned=False):
    server, load = hw["server_cpus"], hw["load_cpus"]
    if pinned:
        require(os.sched_getaffinity(0) == set(server + load), "driver affinity changed")
    for key, value in hardware(server, load).items():
        require(value == hw[key], f"hardware changed for {key}")


def verify_qq_release(build, row, compiler, *, live=False):
    receipt = verify_build_receipt(build, row, compiler, live=live)
    require(set(row["files"]) == set(server_files("qq")), "qq build did not match its receipt")
    counts = dict.fromkeys(("root_unsafe_blocks", "root_uses_mem", "root_extern", "ownership_errors",
                            "possible_leaks", "disproved"), 0)
    for key in ("reachable_trust_count", "reachable_extern_count"):
        counts[key] = receipt[key]
    safety = compiler.get("safety")
    require(isinstance(safety, dict) and all(type(safety.get(k)) is int and safety[k] == v for k, v in counts.items()),
            "invalid qq safety counts")


def verify(build, manifest, *, live=False):
    require(manifest["harness"] == fingerprints(HARNESS), "harness changed after build")
    require(digest(build / "measure") == manifest["launcher_sha256"], "launcher changed after build")
    verify_reference_receipts(build, manifest)
    for name, row in manifest["arms"].items():
        require(name in LABEL and row["label"] == LABEL[name], (name, "server label"))
        if name == "qq":
            compiler = manifest["tools"]["qq"]
            verify_qq_release(build, row, compiler, live=live)
            if live:
                require(compiler.get("std") == std_snapshot(), "qq standard library changed since build")
        require(row["files"] == fingerprints(server_files(name)), f"{name} source changed after build")
        binary = build / name
        require(binary.stat().st_size == row["stripped_bytes"] and digest(binary) == row["binary_sha256"],
                f"{name} executable changed after build")


def runtime_programs(build, names, oha):
    return {**{name: build / name for name in names}, "measure": build / "measure", "oha": oha}


def check_batch_runtime(programs, runtime, hashes):
    current = capture_runtime(programs, extra_variables=RUNTIME_VARIABLES)
    expected = {key: runtime["libraries"][key] for key in programs}
    require(current == dict(runtime, libraries=expected), "runtime libraries or launch settings changed")
    require(all(digest(binary) == hashes[key] for key, binary in programs.items()), "benchmark executable changed")


def check_file_limit(connections):
    require(resource.getrlimit(resource.RLIMIT_NOFILE)[0] >= connections + 128, "raise the open file limit")


def check_grid(connections, workers, server_cpus):
    for name, values, allowed in (("connections", connections, CONNECTIONS),
                                  ("workers", workers, range(1, len(server_cpus) + 1))):
        require(isinstance(values, list) and values and all(type(n) is int and n in allowed for n in values)
                and values == sorted(set(values)), f"invalid {name} selection")


def load_worker_count(cfg):
    count = cfg.get("load_workers", len(cfg["hardware"]["load_cpus"]))
    require(type(count) is int and count > 0, "invalid load worker count")
    return count


def read_settings(out):
    cfg = read(out / "settings.json")
    require(type(cfg["rounds"]) is int and type(cfg["requests"]) is int and type(cfg["smoke"]) is bool,
            "invalid run settings")
    sibling_activity.topology(cfg["hardware"])
    check_grid(cfg["connections"], cfg["workers"], cfg["hardware"]["server_cpus"])
    load_worker_count(cfg)
    require("client_usage" not in cfg or cfg["client_usage"] is True, "invalid load client usage settings")
    if "window_ms" in cfg:
        window_bounds(cfg["window_ms"])
        require(cfg["oha"]["version"] == WINDOW_CLIENT, "unverified measurement window client")
    if "control_requests" in cfg:
        count = cfg["control_requests"]
        expected = sum(len(workload(cfg["profile"], r)) for r in range(cfg["rounds"]))
        require(type(count) is int and count == expected, "invalid workload control request count")
    return cfg


def block_size(names):
    n = len(names)
    return n if n == 1 or n % 2 == 0 else 2 * n


def default_rounds(names):
    block = block_size(names)
    return (9 + block - 1) // block * block


def schedule(names, connections, workers, rounds):
    """Balance positions and immediate predecessors within each configuration."""
    rng = random.Random(20261224)
    cells = [(c, w) for c in connections for w in workers]
    cycles = {cell: round_cycle(rng.sample(names, len(names))) for cell in cells}
    previous = None
    transitions = Counter()
    for i in range(rounds):
        rng.shuffle(cells)
        pending = {cell: cycles[cell][i % len(cycles[cell])] for cell in cells}

        # Choose a different server where possible, then the least used transition.
        # The seeded shuffle breaks ties without changing any cell's row.
        def priority(cell):
            first = pending[cell][0]
            return first == previous, transitions[previous, first]

        while pending:
            cell = min(pending, key=priority) if len(names) > 2 else next(iter(pending))
            row = pending.pop(cell)
            transitions[previous, row[0]] += 1
            previous = row[-1]
            for name in row:
                yield (i, *cell, name)


def read(path):
    return parse_build_json(path.read_bytes())


def save(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, sort_keys=True) + "\n")
    temp.replace(path)


def seal(out, count):
    return dict(count=count, samples=digest(out / "samples.ndjson"), controls=digest(out / "controls.json"),
                settings=digest(out / "settings.json"))


def check_record(path, expected, used):
    # A copy can restore the expected file after the reporter read a different record.
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == expected and identity_json(parse_build_json(raw)) == identity_json(used),
            f"{path.name} changed during replay")


def check_run_files(build, out, manifest, cfg, controls, rows, final):
    # A long replay can outlive the first files it checked. Use the digests from the verified rows.
    expected = batch_files(out, cfg, (row["raw_sha256"] for row in rows))
    require(all(digest(path) == value for path, value in expected.items()), "HTTP batch files changed")
    check_record(build / "build.json", cfg["build"], manifest)
    check_record(out / "settings.json", final["settings"], cfg)
    check_record(out / "controls.json", final["controls"], controls)
    require(final["samples"] == digest(out / "samples.ndjson"), "sample log changed during replay")


def recorded(out, sample_hash=None):
    log = out / "samples.ndjson"
    lines = log.read_bytes() if log.is_file() else b""
    if sample_hash is not None:
        require(sha256(lines).hexdigest() == sample_hash, "sample log changed during replay")
    require(not lines or lines.endswith(b"\n"), "incomplete sample log")
    return [parse_build_json(line) for line in lines.splitlines()]


def record_csv(seen, index, sample):
    first = seen.setdefault(sample["relative_trace_sha256"], index)
    require(first == index, (index, "repeated HTTP CSV from batch", first))


def check_isolation(parser, cfg, rows, *, required):
    missing = [i for i, row in enumerate(rows) if row["vmhwm_kib"] is None]
    status, note, failures = sibling_activity.limits(cfg, rows)
    if failures:
        if missing:
            failures["missing_vmhwm_batches"] = missing
        parser.exit(2, f"HTTP sibling activity exceeded a limit. {json.dumps(failures, sort_keys=True)}\n")
    require(not required or not missing, f"Missing server VmHWM in {len(missing)} of {len(rows)} HTTP batches")
    return status, note, not missing


def verify_rss(row, hw, index):
    page_size = rss_page_size(hw)
    require(valid_rss(None, page_size), "invalid RSS page size")
    for field in RSS:
        require(field in row and valid_rss(row[field], page_size, limit=1 << 63), (index, field))


def verify_rows(out, cfg, manifest, jobs, *, full, pause=None, after_first_replies=False, sample_hash=None):
    records = recorded(out, sample_hash)
    ids = [row["id"] for row in records]
    require(identity_json(ids) == identity_json(jobs[:len(records)]), "sample sequence changed")
    if full:
        require(len(jobs) == len(records), "incomplete run")
        require(set(out.glob("*.csv.gz")) == {raw_file(out, i) for i in range(len(jobs))}, "CSV set")
    hw = cfg["hardware"]
    profile = cfg["profile"]
    for r, expected in enumerate(cfg["inputs"]):
        data = inputs(out, r).read_bytes()
        require(sha256(data).hexdigest() == expected and bodies(workload(profile, r), profile) == data,
                "input changed")
    previous = None
    seen = {}
    for index, row in enumerate(records):
        checkpoint(pause)
        r, c, n, name = jobs[index]
        started = datetime.fromisoformat(row["started"])
        require(started.tzinfo == timezone.utc and (not previous or started > previous), (index, "timestamp"))
        previous = started
        require(row["binary_sha256"] == manifest["arms"][name]["binary_sha256"], (index, "binary changed"))
        require(row["input_sha256"] == cfg["inputs"][r], (index, "input digest"))
        placement = (hw["server_cpus"][:n], hw["load_cpus"])
        require(identity_json((row["server_cpus"], row["load_cpus"])) == identity_json(placement), "CPU sets")
        wall_ns = None
        if cfg.get("client_usage") or "client_usage" in row:
            wall_ns = verify_client_usage(row)["wall_ns"]
        verify_rss(row, hw, index)
        expected = response_sizes(workload(profile, r), row["hits"], cfg["requests"])
        data = raw_file(out, index).read_bytes()
        require(sha256(data).hexdigest() == row["raw_sha256"], (index, "raw CSV changed"))
        calculated = metrics(gzip.decompress(data), c, cfg["requests"], expected,
                             window_ms=cfg.get("window_ms"), after_first_replies=after_first_replies, wall_ns=wall_ns)
        if after_first_replies:
            # Report-only statistics come from this verified CSV and are absent from the saved measurements.
            row.update(calculated.pop("first_replies"))
        require(("established_window" in row) == ("window_ms" in cfg), "measurement window setting changed")
        # Derive any missing trace hashes from the verified bytes of older captures.
        for key in ("trace_sha256", "relative_trace_sha256"):
            row.setdefault(key, calculated[key])
        for k, v in calculated.items():
            require(identity_json(row[k]) == identity_json(v), (index, k, row[k], v))
        record_csv(seen, index, calculated)
    for _ in sibling_activity.verify_windows(cfg, records):
        pass
    return records


def verify_controls(out, names, workers):
    data = read(out / "controls.json")
    require(type(data) is dict and set(data) == {f"{name}-{n}" for name in names for n in workers},
            "incomplete controls")
    require(all(map(is_sha256, data.values())), "invalid control digest")
    require(len(set(data.values())) == 1, ("response mismatch", data))
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("build", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--oha", default="oha")
    parser.add_argument("--server-cpus", type=int, nargs="+", required=True)
    parser.add_argument("--load-cpus", type=int, nargs="+", required=True)
    parser.add_argument("--load-workers", type=int, help="load client workers, defaulting to one per load CPU")
    parser.add_argument("--connections", type=int, nargs="+", choices=CONNECTIONS,
                        help="select connection counts from the default grid")
    parser.add_argument("--workers", type=int, nargs="+",
                        help="select worker counts up to the number of server CPUs")
    parser.add_argument("--profile", choices=PROFILES, default="spread",
                        help="use one pair, compact spread inputs, or varied JSON spread inputs")
    parser.add_argument("--requests", type=int, default=100_000)
    parser.add_argument("--window-ms", type=int, nargs=2, metavar=("START", "END"),
                        help="also verify and report an established-connection interval in milliseconds")
    parser.add_argument("--record-sibling-counters", action="store_true",
                        help="record unused hardware thread activity around each Linux load command")
    parser.add_argument("--rounds", type=int, help="default to complete balanced blocks of at least nine rounds")
    parser.add_argument("--smoke", action="store_true", help="one short validation round")
    parser.add_argument("--comparison", action="store_true",
                        help="require qq, a reference server, server VmHWM and verified sibling limits")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--pause-file", type=Path, help="yield between samples if this file is present")
    args = parser.parse_args()
    if args.comparison and args.smoke:
        parser.error("use http/run.py directly for smoke tests")
    out, build = args.out.resolve(), args.build.resolve()
    active_window = out / "window-active.json"
    require(not active_window.exists(), "interrupted measurement window, keep this run and start a new cohort")
    saved = read_settings(out) if args.resume else None
    # A resumed cohort must keep the observation policy used for its first sample.
    record_siblings = args.record_sibling_counters or (
        args.comparison if saved is None else sibling_activity.CLOCK_TICKS in saved
    )
    window_ms = args.window_ms if args.window_ms is not None or saved is None else saved.get("window_ms")
    window_args = {}
    if window_ms is not None:
        window_bounds(window_ms)
        window_args["window_ms"] = window_ms
    load_workers = args.load_workers
    if load_workers is None:
        load_workers = load_worker_count(saved) if saved is not None else len(args.load_cpus)
    if load_workers < 1:
        parser.error("--load-workers must be positive")
    defaults = {"connections": list(CONNECTIONS), "workers": list(range(1, len(args.server_cpus) + 1))}
    grid = saved if saved is not None else defaults
    connections = sorted(args.connections) if args.connections is not None else grid["connections"]
    workers = sorted(args.workers) if args.workers is not None else grid["workers"]
    check_grid(connections, workers, args.server_cpus)
    check_file_limit(max(connections))
    oha = Path(shutil.which(args.oha) or args.oha).absolute()
    manifest = read(build / "build.json")
    # Reference-only builds can supply executables, but the report needs a qq row.
    names = list(manifest["arms"])
    require("qq" in names, "an HTTP run requires a qq server in the build")
    if args.comparison:
        require(len(names) > 1, "a comparison requires qq and at least one reference server")
    verify(build, manifest, live=True)
    if os.environ.get("QQ_BIN"):
        check_compiler(manifest["tools"]["qq"]["sha256"])
    if args.smoke:
        args.rounds, args.requests = 1, 12_000
    else:
        if args.rounds is None:
            args.rounds = saved["rounds"] if saved is not None else default_rounds(names)
        require(args.rounds >= 9 and args.requests >= 100_000, "use --smoke for a shorter run")
        if args.comparison and not args.resume:
            block = block_size(names)
            if args.rounds % block:
                parser.error(f"--comparison requires complete blocks of {block} rounds for {len(names)} servers. "
                             f"Use --rounds {default_rounds(names)} or omit --rounds.")
    tasks = [workload(args.profile, i) for i in range(args.rounds)]
    payloads = [bodies(round_tasks, args.profile) for round_tasks in tasks]
    cases = list(zip(tasks, payloads, strict=True))
    runtime = capture_runtime(runtime_programs(build, names, oha), extra_variables=RUNTIME_VARIABLES)
    hw = hardware(args.server_cpus, args.load_cpus)
    settings = dict(hardware=hw, build=digest(build / "build.json"),
                    oha=tool(oha), runtime=runtime, client_usage=True, load_workers=load_workers,
                    rounds=args.rounds, requests=args.requests, connections=connections,
                    workers=workers, smoke=args.smoke, profile=args.profile,
                    control_requests=sum(map(len, tasks)),
                    inputs=[sha256(data).hexdigest() for data in payloads], **window_args)
    sibling_cpus = {}
    if record_siblings:
        settings[sibling_activity.CLOCK_TICKS] = os.sysconf("SC_CLK_TCK")
        _, groups = sibling_activity.configuration(settings)
        sibling_cpus = {n: sibling_activity.monitored(groups, args.server_cpus[:n], args.load_cpus) for n in workers}
    guarded = bool(window_args) or record_siblings
    if window_args:
        require(settings["oha"]["version"] == WINDOW_CLIENT, f"measurement windows require {WINDOW_CLIENT}")
    if args.resume:
        require(saved.get("runtime") == settings["runtime"], "runtime libraries or launch settings changed")
        prior = dict(saved, load_workers=load_worker_count(saved))
        require(identity_json(prior) == identity_json(settings), "run configuration changed")
        settings = saved
        require(not (out / "complete.json").exists(), "run already complete")
    else:
        out.mkdir(parents=True)
        save(out / "settings.json", settings)
        for i, data in enumerate(payloads):
            inputs(out, i).write_bytes(data)
    if record_siblings:
        os.sched_setaffinity(0, set(args.server_cpus + args.load_cpus))
    jobs = list(schedule(names, connections, workers, args.rounds))
    done = verify_rows(out, settings, manifest, jobs, full=False, pause=args.pause_file)
    seen = {row["relative_trace_sha256"]: i for i, row in enumerate(done)}
    measure = build / "measure"
    controls = {}
    for n in workers:
        for name in names:
            checkpoint(args.pause_file)
            controls[f"{name}-{n}"] = validate(measure, build / name, args.server_cpus[:n], cases)
    require(len(set(controls.values())) == 1, ("response mismatch", controls))
    if done or (out / "controls.json").exists():
        require(verify_controls(out, names, workers) == controls, "control responses changed")
    else:
        save(out / "controls.json", controls)
    print(f"Verified {len(controls)} controls and {len(done)} prior samples out of {len(jobs)}.", flush=True)
    hashes = {name: row["binary_sha256"] for name, row in manifest["arms"].items()}
    hashes.update(measure=manifest["launcher_sha256"], oha=settings["oha"]["sha256"])
    with (out / "samples.ndjson").open("ab", buffering=0) as stream:
        for index, job in enumerate(jobs[len(done):], len(done)):
            checkpoint(args.pause_file)
            r, c, n, name = job
            body = inputs(out, r)
            require(digest(body) == settings["inputs"][r], "load inputs changed")
            programs = runtime_programs(build, (name,), oha)
            check_batch_runtime(programs, runtime, hashes)
            check_batch_hardware(hw, pinned=record_siblings)
            raw = raw_file(out, index)
            pending = raw.with_suffix(".pending")
            if args.resume and not guarded:
                # A stop before the journal append can leave a published CSV for this slot.
                retain_unrecorded(raw)
            start = datetime.now(timezone.utc).isoformat()
            if guarded:
                # A failed observed batch must not be retried in this cohort.
                with active_window.open("x") as active:
                    print(json.dumps(dict(id=job, index=index, started=start)), file=active)
            capture_args = dict(window_args)
            if idle := sibling_cpus.get(n):
                capture_args["observe_client"] = partial(sibling_activity.observe, cpus=idle)
            try:
                row = sample(measure, build / name, args.server_cpus[:n], oha, args.load_cpus, load_workers,
                             tasks[r], body, c, args.requests, pending, **capture_args)
                check_batch_runtime(programs, runtime, hashes)
                check_batch_hardware(hw, pinned=record_siblings)
                require(digest(body) == settings["inputs"][r], "load inputs changed")
                verify_rss(row, hw, index)
                record_csv(seen, index, row)
                pending.replace(raw)
            except BaseException as exc:
                if not guarded:
                    try:
                        retain_unrecorded(raw)
                    except OSError as retain_error:
                        exc.add_note(f"could not retain unrecorded CSV for {raw}: {retain_error}")
                raise
            row.update(id=job, started=start, binary_sha256=hashes[name], input_sha256=settings["inputs"][r])
            entry = (json.dumps(row) + "\n").encode("ascii")
            written = stream.write(entry)
            if written != len(entry):
                # Keep the preceding complete samples readable on resume.
                stream.truncate(stream.tell() - written)
                raise OSError("short write to sample log")
            if guarded:
                active_window.unlink()
            print(index+1, job, f'{row["rps"]:.0f} req/s', flush=True)
    print("Replaying every CSV before finalization", flush=True)
    final = seal(out, len(jobs))
    rows = verify_rows(out, settings, manifest, jobs, full=True, pause=args.pause_file, sample_hash=final["samples"])
    verify(build, manifest, live=True)
    require(digest(oha) == settings["oha"]["sha256"], "load generator changed during run")
    check_run_files(build, out, manifest, settings, controls, rows, final)
    # Keep a completed capture available for replay even when it fails isolation.
    save(out / "complete.json", final)
    if args.comparison:
        sibling_activity.require_comparison(settings, args.rounds % block_size(names) == 0)
        check_isolation(parser, settings, rows, required=True)


if __name__ == "__main__":
    main()
