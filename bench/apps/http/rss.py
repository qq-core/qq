"""Sample Linux server RSS in separate runs of the checked HTTP workload."""

import argparse
from contextlib import contextmanager
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
import resource
import shutil
from statistics import median
import sys
from threading import Event, Thread
from time import monotonic_ns

import load

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apps.flagship import identity_json, rss_page_size, valid_rss
from apps.http import run
from apps.http.sibling_activity import topology
from apps.rg.isolation import MAX_TOPOLOGY_CPUS, cpu_group
from check import PROFILES, bodies, require, workload

SAMPLER_SOURCE = "rss-sampler.py"
RSS_SCHEMA = 4


@contextmanager
def server_proc(launcher, exe):
    with load.server_process(launcher, exe) as (proc, _):
        yield proc


def read_rss(proc):
    start = monotonic_ns()
    fd = os.open("smaps_rollup", os.O_RDONLY, dir_fd=proc)
    with os.fdopen(fd, encoding="ascii") as file:
        for line in file:
            if line.startswith("Rss:"):
                _, value, unit = line.split()
                require(unit == "kB" and value.isdecimal() and int(value) > 0, "invalid server RSS")
                return [start, monotonic_ns(), int(value)]
    raise ValueError("server smaps_rollup has no RSS reading")


def observer_shares_core(hw):
    measured = topology(hw)
    cpu = hw["observer_cpu"]
    siblings = cpu_group(hw["observer_siblings"], MAX_TOPOLOGY_CPUS)
    require(type(cpu) is int and cpu not in measured and siblings and cpu in siblings, "invalid RSS observer CPU")
    require(all(siblings == group or siblings.isdisjoint(group) for group in measured.values()),
            "inconsistent RSS observer topology")
    return siblings in measured.values()


def check_observer(cpu, siblings, governor, *, worker):
    mask = os.sched_getaffinity(0)
    require(mask == {cpu} if worker else cpu in mask, "observer affinity changed")
    require(run.physical(cpu) == siblings, "observer topology changed")
    require(run.governor(cpu) == governor, "observer governor changed")


@contextmanager
def observe(launcher, *, exe, cpu, interval_ms, trace, check):
    ready, stop = Event(), Event()
    points, errors = [], []

    def collect():
        try:
            os.sched_setaffinity(0, {cpu})
            with server_proc(launcher, exe) as proc:
                check(worker=True)
                points.append(read_rss(proc))
                ready.set()
                while not stop.wait(interval_ms / 1000):
                    points.append(read_rss(proc))
                points.append(read_rss(proc))
                check(worker=True)
        except Exception as error:
            errors.append(error)
            ready.set()

    def check_error():
        if errors:
            raise RuntimeError("could not sample server RSS") from errors[0]

    worker = Thread(target=collect, daemon=True)
    worker.start()
    try:
        require(ready.wait(10), "server RSS sampler did not start")
        check_error()
        trace["batch_start_ns"] = monotonic_ns()
        yield
        trace["batch_end_ns"] = monotonic_ns()
    finally:
        stop.set()
        worker.join(10)
    require(not worker.is_alive(), "server RSS sampler did not stop")
    check_error()
    trace["points"] = points


def peak_inputs(summary, row):
    return dict(summary, **{key: row[key] for key in load.RSS})


def summarize_trace(trace, settings):
    page_size = rss_page_size(settings["hardware"])
    interval_ns = settings["interval_ms"] * 1_000_000
    start, end, points = (trace[k] for k in ("batch_start_ns", "batch_end_ns", "points"))
    require(type(start) is int and type(end) is int and start < end, "invalid RSS batch interval")
    require(isinstance(points, list) and len(points) >= 2, "missing server RSS observations")
    last = 0
    for i, point in enumerate(points):
        require(isinstance(point, list) and len(point) == 3 and all(type(n) is int for n in point),
                "invalid RSS observation")
        before, after, kib = point
        require(0 < before and last <= before <= after and valid_rss(kib, page_size, limit=1 << 63),
                "invalid RSS observation order or value")
        # The sampler waits after each completed read. Shutdown triggers the final read immediately.
        if 0 < i < len(points) - 1:
            require(before - last >= interval_ns, "RSS read started before the sampling interval elapsed")
        last = after
    require(points[0][1] <= start and end <= points[-1][0], "RSS observations must bracket the batch")
    batch_samples = sum(start <= before and after <= end for before, after, _ in points[1:-1])
    require(batch_samples > 0, "no RSS observations completed during the batch")
    return dict(samples=len(points), batch_samples=batch_samples, sampled_max_kib=max(point[2] for point in points),
                max_read_ns=max(after - before for before, after, _ in points),
                max_interval_ns=max(right[0] - left[0] for left, right in zip(points, points[1:])))


def save_record(path, value):
    run.save(path, value)
    data = path.read_bytes()
    require(identity_json(run.parse_build_json(data)) == identity_json(value), "RSS record changed while saving")
    return sha256(data).hexdigest()


def check_inputs(build, out, cfg, recorded, batches, sampler):
    # A run can take minutes. Recheck the bytes from earlier batches before publishing.
    expected = load.batch_files(out, cfg, batches)
    expected[build / "build.json"] = cfg["build_sha256"]
    expected[sampler] = cfg["sampler_sha256"]
    expected.update((out / name, value) for name, value in recorded.items())
    require(all(run.digest(path) == value for path, value in expected.items()), "RSS inputs changed")


def capture(args):
    run.checkpoint(args.pause_file)
    build, out = args.build.resolve(), args.out.resolve()
    require(not out.exists(), "use a new RSS output directory")
    require(type(args.interval_ms) is int and args.interval_ms > 0, "RSS interval must be positive")
    hw = run.hardware(args.server_cpus, args.load_cpus)
    require(args.observer_cpu in os.sched_getaffinity(0), "observer CPU outside the allowed set")
    siblings = run.physical(args.observer_cpu)
    observer = partial(check_observer, args.observer_cpu, siblings, run.governor(args.observer_cpu))
    hw.update(observer_cpu=args.observer_cpu, observer_siblings=siblings)
    hw["observer_shares_core"] = observer_shares_core(hw)
    workers = len(args.server_cpus)
    load_workers = args.load_workers if args.load_workers is not None else len(args.load_cpus)
    require(load_workers > 0, "load worker count must be positive")
    require(resource.getrlimit(resource.RLIMIT_NOFILE)[0] >= args.connections + 128, "raise the open file limit")
    manifest_path = build / "build.json"
    raw_manifest = manifest_path.read_bytes()
    manifest = run.parse_build_json(raw_manifest)
    run.verify(build, manifest, live=True)
    names = list(manifest["arms"])
    require(names, "expected at least one server")
    oha = Path(shutil.which(args.oha) or args.oha).resolve(strict=True)
    programs = run.runtime_programs(build, names, oha)
    runtime = run.capture_runtime(programs, extra_variables=run.RUNTIME_VARIABLES)
    tool = run.tool(oha)
    hashes = {name: manifest["arms"][name]["binary_sha256"] for name in names}
    hashes.update(measure=manifest["launcher_sha256"], oha=tool["sha256"])
    rounds = 1 if args.smoke else run.default_rounds(names)
    requests = 12_000 if args.smoke else args.requests
    require(requests > args.connections, "requests must exceed connections")
    tasks_by_round = [workload(args.profile, i) for i in range(rounds)]
    cases = [(tasks, bodies(tasks, args.profile)) for tasks in tasks_by_round]
    sampler = Path(__file__).read_bytes()
    settings = dict(rss_schema=RSS_SCHEMA, hardware=hw, build_sha256=sha256(raw_manifest).hexdigest(),
                    sampler_sha256=sha256(sampler).hexdigest(), oha=tool, runtime=runtime,
                    programs=names, binary_sha256=hashes, connections=args.connections,
                    load_workers=load_workers, interval_ms=args.interval_ms, profile=args.profile,
                    rounds=rounds, requests=requests, smoke=args.smoke)
    out.mkdir(parents=True)
    (out / SAMPLER_SOURCE).write_bytes(sampler)
    for i, (_, data) in enumerate(cases):
        run.inputs(out, i).write_bytes(data)
    settings["inputs"] = [sha256(data).hexdigest() for _, data in cases]
    recorded = {"rss-settings.json": save_record(out / "rss-settings.json", settings)}
    measure = build / "measure"
    controls = {}
    for name in names:
        run.checkpoint(args.pause_file)
        controls[name] = load.validate(measure, build / name, args.server_cpus, cases)
    require(len(set(controls.values())) == 1, "server control responses differ")
    recorded["rss-controls.json"] = save_record(out / "rss-controls.json", controls)
    results = {name: [] for name in names}

    def check_batch(live, body, round_index):
        run.check_batch_runtime(live, runtime, hashes)
        run.check_batch_hardware(hw)
        observer(worker=False)
        require(run.digest(body) == settings["inputs"][round_index], "load inputs changed")

    jobs = run.schedule(names, [args.connections], [workers], rounds)
    observations = sha256()
    seen = {}
    batches = []
    with (out / "rss-observations.ndjson").open("xb") as stream:
        for index, (i, connections, _, name) in enumerate(jobs):
            run.checkpoint(args.pause_file)
            tasks, _ = cases[i]
            body = run.inputs(out, i)
            trace = {}
            exe = build / name
            monitor = partial(observe, exe=exe, cpu=args.observer_cpu, interval_ms=args.interval_ms,
                              trace=trace, check=observer)
            live = run.runtime_programs(build, (name,), oha)
            check_batch(live, body, i)
            raw = run.raw_file(out, index)
            sample = load.sample(measure, exe, args.server_cpus, oha, args.load_cpus, load_workers,
                                 tasks, body, connections, requests, raw, observe=monitor)
            check_batch(live, body, i)
            run.record_csv(seen, index, sample)
            batches.append(sample["raw_sha256"])
            run.verify_rss(sample, hw, index)
            summary = summarize_trace(trace, settings)
            checks = {k: sample[k] for k in ("hits", "requests", "response_bytes", "raw_sha256", *load.RSS)}
            results[name].append(peak_inputs(summary, sample))
            row = dict(index=index, round=i, program=name, **checks, **trace, **summary)
            entry = (json.dumps(row) + "\n").encode()
            require(stream.write(entry) == len(entry), "short RSS observation write")
            stream.flush()
            observations.update(entry)
    recorded["rss-observations.ndjson"] = observations.hexdigest()
    run.checkpoint(args.pause_file)
    summary = dict(summarize(settings, results), input_sha256=recorded)
    run.verify(build, manifest, live=True)
    require(run.digest(__file__) == settings["sampler_sha256"], "memory run sources changed")
    require(run.digest(oha) == hashes["oha"], "load generator changed during run")
    check_inputs(build, out, settings, recorded, batches, out / SAMPLER_SOURCE)
    save_record(out / "rss-summary.json", summary)
    print_summary(summary)


def summarize_peak(rows, field):
    readings = [row for row in rows if row[field] is not None]
    paired = [row for row in readings if row["end_kib"] is not None]
    return dict(median_kib=median(row[field] for row in readings) if readings else None,
                readings=len(readings), final_comparisons=len(paired),
                below_final_rss=sum(row[field] < row["end_kib"] for row in paired),
                below_sampled_rss=sum(row[field] < row["sampled_max_kib"] for row in readings))


def summarize(settings, results):
    summaries = {name: dict(runs=len(rows), min_samples=min(row["samples"] for row in rows),
                            min_batch_samples=min(row["batch_samples"] for row in rows),
                            median_sampled_max_kib=median(row["sampled_max_kib"] for row in rows),
                            max_interval_ns=max(row["max_interval_ns"] for row in rows))
                 for name, rows in results.items()}
    schema = settings.get("rss_schema", 0)
    for name, rows in results.items():
        if schema >= 3:
            summaries[name]["vmhwm"] = summarize_peak(rows, "vmhwm_kib")
        if schema >= 4:
            summaries[name]["wait4"] = summarize_peak(rows, "peak_kib")
    note = ("Samples bracket the checked HTTP batch, including the probes around the load command. "
            "Sampled RSS can miss peaks between reads. These runs are separate from performance timing.")
    if settings["hardware"]["observer_shares_core"]:
        note += " The observer shares a physical core with the server or load client."
    if settings["smoke"]:
        note += " This smoke run has one round."
    return dict(programs=summaries, note=note)


def print_summary(summary):
    print(summary["note"])
    for name, values in summary["programs"].items():
        print(f'{name}  {values["median_sampled_max_kib"]:g} KiB median sampled maximum  '
              f'{values["min_batch_samples"]} minimum in-batch samples  '
              f'{values["max_interval_ns"] / 1e6:.2f} ms longest sample interval')
    print("Linux reports VmHWM after the final probe and the wait4 peak on exit. Readings are paired by batch.")
    for source, label in (("vmhwm", "VmHWM"), ("wait4", "wait4 peak")):
        consistent = True
        for name, values in summary["programs"].items():
            peak = values[source]
            kib = peak["median_kib"]
            reading = "unavailable" if kib is None else f"{kib:g} KiB"
            print(f'{name}  median {label} {reading}  {peak["readings"]} of {values["runs"]} readings  '
                  f'{peak["below_final_rss"]} of {peak["final_comparisons"]} below final RSS  '
                  f'{peak["below_sampled_rss"]} of {peak["readings"]} below sampled RSS')
            if peak["final_comparisons"] != values["runs"] or peak["below_final_rss"] or peak["below_sampled_rss"]:
                consistent = False
        if not consistent:
            print(f"Incomplete or inconsistent {label} readings cannot support a peak RSS ranking.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--oha", default="oha")
    parser.add_argument("--server-cpus", nargs="+", type=int, required=True)
    parser.add_argument("--load-cpus", nargs="+", type=int, required=True)
    parser.add_argument("--load-workers", type=int)
    parser.add_argument("--observer-cpu", type=int, required=True)
    parser.add_argument("--connections", type=int, choices=run.CONNECTIONS, required=True)
    parser.add_argument("--profile", choices=PROFILES, default="spread")
    parser.add_argument("--requests", type=int, default=100_000)
    parser.add_argument("--interval-ms", type=int, default=5)
    parser.add_argument("--pause-file", type=Path, help="exit 75 between batches while this file is present")
    parser.add_argument("--smoke", action="store_true", help="sample one short validation round")
    capture(parser.parse_args())


if __name__ == "__main__":
    main()
