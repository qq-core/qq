"""Verify and summarize a saved HTTP RSS run without launching any processes."""

import argparse
import gzip
from hashlib import sha256
from pathlib import Path
from statistics import median

import load
import run
from apps.runtime import validate_runtime
from check import bodies, is_sha256, require, response_sizes, workload
from rss import RSS_SCHEMA, SAMPLER_SOURCE, check_inputs, print_summary, summarize, summarize_trace


def verify_settings(cfg, manifest):
    names = list(manifest["arms"])
    require(names and cfg["programs"] == names, "RSS server order changed")
    connections, requests, rounds, smoke = (cfg[k] for k in ("connections", "requests", "rounds", "smoke"))
    require(type(connections) is int and connections in run.CONNECTIONS
            and type(requests) is int and requests > connections
            and type(smoke) is bool and type(rounds) is int
            and rounds == (1 if smoke else run.default_rounds(names))
            and (not smoke or requests == 12_000), "invalid RSS load settings")
    require(type(cfg["interval_ms"]) is int and cfg["interval_ms"] > 0 and is_sha256(cfg["sampler_sha256"]),
            "invalid RSS sampler settings")
    run.load_worker_count(cfg)
    hw = cfg["hardware"]
    require(hw["server_cpus"] and hw["load_cpus"] and hw["observer_cpu"] not in hw["server_cpus"] + hw["load_cpus"]
            and type(hw["observer_shares_core"]) is bool
            and hw["observer_shares_core"] == (hw["observer_siblings"] in hw["siblings"]), "invalid RSS observer CPU")
    hashes = {name: manifest["arms"][name]["binary_sha256"] for name in names}
    hashes.update(measure=manifest["launcher_sha256"], oha=cfg["oha"]["sha256"])
    require(all(map(is_sha256, hashes.values())) and cfg["binary_sha256"] == hashes, "RSS binary digests changed")
    validate_runtime(cfg["runtime"], hashes)
    return names


def replay_row(out, index, row, cfg, tasks):
    requests = cfg["requests"]
    require(type(row["requests"]) is int and row["requests"] == requests, (index, "RSS request count changed"))
    expected = response_sizes(tasks, row["hits"], requests)
    data = run.raw_file(out, index).read_bytes()
    require(sha256(data).hexdigest() == row["raw_sha256"], (index, "RSS raw CSV changed"))
    metrics = load.metrics(gzip.decompress(data), cfg["connections"], requests, expected)
    require(type(row["response_bytes"]) is int and metrics["response_bytes"] == row["response_bytes"],
            (index, "RSS response bytes changed"))
    for field in load.RSS:
        require(row[field] is None or (type(row[field]) is int and row[field] > 0), (index, field))
    summary = summarize_trace(row)
    require(all(type(row[k]) is int and row[k] == v for k, v in summary.items()),
            (index, "RSS observation summary changed"))
    require(row["batch_end_ns"] - row["batch_start_ns"] >= round(metrics["span_s"] * 1e9),
            (index, "RSS batch is shorter than the checked HTTP load"))
    return dict(summary, vmhwm_kib=row["vmhwm_kib"], end_kib=row["end_kib"])


def summarize_vmhwm(rows):
    readings = [row for row in rows if row["vmhwm_kib"] is not None]
    paired = [row for row in readings if row["end_kib"] is not None]
    return dict(median_kib=median(row["vmhwm_kib"] for row in readings) if readings else None,
                readings=len(readings), final_comparisons=len(paired),
                below_final_rss=sum(row["vmhwm_kib"] < row["end_kib"] for row in paired),
                below_sampled_rss=sum(row["vmhwm_kib"] < row["sampled_max_kib"] for row in readings))


def replay(build, out, *, sampler=None, pause=None):
    run.checkpoint(pause)
    recorded = {}

    def read_input(name):
        data = (out / name).read_bytes()
        recorded[name] = sha256(data).hexdigest()
        return data

    cfg = run.parse_build_json(read_input("rss-settings.json"))
    has_digests = "rss_schema" in cfg
    if has_digests:
        require(type(cfg["rss_schema"]) is int and cfg["rss_schema"] == RSS_SCHEMA, "unknown RSS schema")
    sampler = out / SAMPLER_SOURCE if sampler is None else sampler
    require(sampler.is_file() and run.digest(sampler) == cfg["sampler_sha256"],
            "RSS sampler source does not match capture. Use --sampler for an earlier capture.")
    raw_manifest = (build / "build.json").read_bytes()
    require(cfg["build_sha256"] == sha256(raw_manifest).hexdigest(), "RSS build manifest changed")
    manifest = run.parse_build_json(raw_manifest)
    run.verify(build, manifest)
    names = verify_settings(cfg, manifest)
    controls = run.parse_build_json(read_input("rss-controls.json"))
    require(set(controls) == set(names) and all(map(is_sha256, controls.values()))
            and len(set(controls.values())) == 1, "RSS control responses differ")
    tasks = [workload(cfg["profile"], i) for i in range(cfg["rounds"])]
    require(len(cfg["inputs"]) == len(tasks), "incomplete RSS workload")
    for i, expected in enumerate(cfg["inputs"]):
        data = run.inputs(out, i).read_bytes()
        require(sha256(data).hexdigest() == expected and bodies(tasks[i], cfg["profile"]) == data, "RSS input changed")
    jobs = list(run.schedule(names, [cfg["connections"]], [len(cfg["hardware"]["server_cpus"])], cfg["rounds"]))
    log = read_input("rss-observations.ndjson")
    saved = run.read(out / "rss-summary.json")
    if has_digests:
        require(isinstance(saved, dict) and saved.get("input_sha256") == recorded, "RSS inputs changed")
    lines = log.splitlines()
    require(log.endswith(b"\n") and len(lines) == len(jobs), "incomplete RSS observation log")
    require(set(out.glob("*.csv.gz")) == {run.raw_file(out, i) for i in range(len(jobs))}, "RSS raw CSV set changed")
    results = {name: [] for name in names}
    previous_read_end = 0
    for i, ((r, _, _, name), line) in enumerate(zip(jobs, lines, strict=True)):
        run.checkpoint(pause)
        row = run.parse_build_json(line)
        require(type(row["index"]) is int and row["index"] == i and type(row["round"]) is int
                and row["round"] == r and row["program"] == name, "RSS observation sequence changed")
        results[name].append(replay_row(out, i, row, cfg, tasks[r]))
        require(row["points"][0][0] >= previous_read_end, "RSS jobs overlap")
        previous_read_end = row["points"][-1][1]
    run.checkpoint(pause)
    summary = summarize(cfg, results)
    check_inputs(out, recorded)
    if has_digests:
        summary["input_sha256"] = recorded
    require(summary == saved, "RSS run summary changed")
    if not has_digests:
        summary["note"] += " This run lacks input digests. Its VmHWM readings cannot support a peak RSS ranking."
    for name, rows in results.items():
        summary["programs"][name]["vmhwm"] = summarize_vmhwm(rows)
    return summary


def print_replay(summary):
    print_summary(summary)
    print("Linux VmHWM is read after the final probe. Each comparison uses readings from the same batch.")
    consistent = True
    for name, values in summary["programs"].items():
        peak = values["vmhwm"]
        kib = peak["median_kib"]
        reading = "unavailable" if kib is None else f"{kib:g} KiB"
        print(f'{name}  median VmHWM {reading}  {peak["readings"]} of {values["runs"]} readings  '
              f'{peak["below_final_rss"]} of {peak["final_comparisons"]} below final RSS  '
              f'{peak["below_sampled_rss"]} of {peak["readings"]} below sampled RSS')
        if peak["final_comparisons"] != values["runs"] or peak["below_final_rss"] or peak["below_sampled_rss"]:
            consistent = False
    if not consistent:
        print("Incomplete or inconsistent VmHWM readings cannot support a peak RSS ranking.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("build", type=Path, help="original build directory, with its matching HTTP benchmark sources")
    parser.add_argument("out", type=Path, help="completed rss.py output directory")
    parser.add_argument("--sampler", type=Path, help="exact sampler source for an older capture without a copy")
    parser.add_argument("--pause-file", type=Path, help="exit 75 between batches while this file is present")
    args = parser.parse_args()
    print_replay(replay(args.build, args.out, sampler=args.sampler, pause=args.pause_file))


if __name__ == "__main__":
    main()
