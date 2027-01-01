"""Verify and summarize a completed Linux qq-http run."""

import argparse
import itertools
import json
from collections import Counter, defaultdict
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from statistics import median, quantiles

from build import digest
from check import bodies, is_sha256, require, workload
from load import AFTER_FIRST_REPLIES, MIN_AFTER_FIRST_REPLIES, PERCENTILES, RSS, WINDOW_MIN_STARTS
from apps.flagship import identity_json
from apps.http import sibling_activity
from apps.http.run import (block_size, check_isolation, check_run_files, load_worker_count, read, read_settings,
                           schedule, seal, verify, verify_controls, verify_rows)
from apps.runtime import validate_runtime

PEAK_RSS = ("vmhwm_kib", "peak_kib")


def spread(values):
    available = [x for x in values if x is not None]
    if not available:
        return {"n": 0}
    q1, _, q3 = quantiles(available, n=4, method="inclusive") if len(available) > 1 else available * 3
    return dict(n=len(available), median=median(available), q1=q1, q3=q3, low=min(available), high=max(available))


def ratio_spread(ratios):
    # Interpolate before converting to JSON numbers so a decimal tie stays on the correct side of rounding.
    stats = spread(Fraction(n, d) for n, d in ratios)
    return {k: v if k == "n" else float(v) for k, v in stats.items()}


def time_spread(values, ns_per_unit):
    return ratio_spread((round(x * ns_per_unit), ns_per_unit) for x in values if x is not None)


def complete_latency(values):
    stats = time_spread(values, 1_000)
    return stats["n"], stats if stats["n"] == len(values) else {"n": 0}


def rss_checks(rows):
    checks = {field: {"missing": sum(row[field] is None for row in rows)} for field in RSS}
    for field in PEAK_RSS:
        checks[field]["below_final_rss"] = sum(
            row[field] is not None and row["end_kib"] is not None and row[field] < row["end_kib"]
            for row in rows
        )
    return checks


def peak_rss_consistent(checks):
    return not checks["end_kib"]["missing"] and all(
        not checks[field]["missing"] and not checks[field]["below_final_rss"] for field in PEAK_RSS
    )


def unmatched_requests(a, b):
    # Hit counts share the same body order within a round. Each replacement removes
    # one surplus and fills one deficit, so half the absolute difference suffices.
    return sum(abs(x - y) for x, y in zip(a["hits"], b["hits"], strict=True)) // 2


def max_unmatched_requests(rows):
    by_round = defaultdict(list)
    for row in rows:
        by_round[row["id"][0]].append(row)
    worst = Counter()
    for batch in by_round.values():
        for a, b in itertools.combinations(batch, 2):
            changed = unmatched_requests(a, b)
            for name in (a["id"][-1], b["id"][-1]):
                worst[name] = max(worst[name], changed)
    return worst


def varied_counts(row):
    tasks = workload("varied", row["id"][0])
    counts = Counter()
    for body, hits in zip(bodies(tasks, "varied").splitlines(), row["hits"], strict=True):
        counts[len(body)] += hits
    return counts


def paired_ratios(qq, selected):
    def latency_ratios(values):
        return ratio_spread((round(a * 1000), round(b * 1000)) for a, b in values)

    # Whole batches match request counts. Fixed windows match duration instead.
    pairs = [(qq[row["id"][0]], row) for row in selected]
    ratios = {
        "max_unmatched_requests": max(unmatched_requests(q, ref) for q, ref in pairs),
        "rps": ratio_spread((round(ref["span_s"] * 1e9), round(q["span_s"] * 1e9)) for q, ref in pairs),
        "p99.9": latency_ratios((q["latency_us"]["p99.9"], ref["latency_us"]["p99.9"]) for q, ref in pairs),
    }
    if "established_window" in selected[0]:
        windows = [(q["established_window"], ref["established_window"]) for q, ref in pairs]
        tails = [(q["p999_us"], ref["p999_us"]) for q, ref in windows
                 if q["p999_us"] is not None and ref["p999_us"] is not None]
        ratios["established_window"] = {
            "rps": ratio_spread((q["completions"], ref["completions"]) for q, ref in windows),
            "p999_batches": len(tails),
            "p99.9": latency_ratios(tails) if len(tails) == len(pairs) else {"n": 0},
        }
    return ratios


def summarize(manifest, cfg, rows, *, after_first_replies=False, paired=False):
    for n in cfg["workers"]:
        for c in cfg["connections"]:
            batches = [row for row in rows if row["id"][1:3] == [c, n]]
            unmatched = max_unmatched_requests(batches)
            if paired:
                qq = {row["id"][0]: row for row in batches if row["id"][-1] == "qq"}
            for name, arm in manifest["arms"].items():
                selected = [row for row in batches if row["id"][-1] == name]
                require(len(selected) == cfg["rounds"], (n, c, name))
                result = dict(name=name, workers=n, connections=c, binary_sha256=arm["binary_sha256"])
                if paired and name != "qq":
                    result["qq_over_reference"] = paired_ratios(qq, selected)
                if len(manifest["arms"]) > 1:
                    result["max_unmatched_requests"] = unmatched[name]
                if cfg.get("profile") == "varied":
                    mixes = [varied_counts(row) for row in selected]
                    result["request_body_bytes"] = spread(sum(size * n for size, n in mix.items()) for mix in mixes)
                    result["requests_by_body_bytes"] = {
                        str(size): spread(mix[size] for mix in mixes) for size in sorted(set().union(*mixes))
                    }
                for k in (*RSS, "after_first_wave"):
                    result[k] = spread(row[k] for row in selected)
                result["startup_fraction"] = ratio_spread(
                    (row["requests"] - row["after_first_wave"], row["requests"]) for row in selected)
                # Recover summed request time from the verified fsum ratio and its original span.
                # At most 4,096 connections run for 120 seconds, below 2**49 active nanoseconds.
                spans = [row["span_s"] * 1_000_000_000 for row in selected]
                result["avg_inflight"] = ratio_spread((round(row["avg_inflight"] * span), round(span))
                                                      for row, span in zip(selected, spans, strict=True))
                result["rps"] = ratio_spread((row["requests"] * 1_000_000_000, round(span))
                                             for row, span in zip(selected, spans, strict=True))
                result["span_s"] = ratio_spread((round(span), 1_000_000_000) for span in spans)
                for k in ("max_dial_ms", "first_wave_ms"):
                    result[k] = time_spread((row[k] for row in selected), 1_000_000)
                result["rss_checks"] = rss_checks(selected)
                for p in PERCENTILES:
                    result[p] = time_spread((row["latency_us"][p] for row in selected), 1_000)
                if cfg.get("client_usage"):
                    usage = [row["client_usage"] for row in selected]
                    result["client_wall_ms"] = ratio_spread((u["wall_ns"], 1_000_000) for u in usage)
                    result["client_cpu_percent"] = ratio_spread(
                        ((u["user_us"] + u["system_us"]) * 100_000, u["wall_ns"] * len(row["load_cpus"]))
                        for u, row in zip(usage, selected, strict=True))
                if "window_ms" in cfg:
                    windows = [row["established_window"] for row in selected]
                    start, stop = cfg["window_ms"]
                    summary = {key: spread(window[key] for window in windows) for key in ("starts", "completions")}
                    summary["rps"] = ratio_spread((w["completions"] * 1_000, stop - start) for w in windows)
                    summary["p999_batches"], summary["p999_us"] = complete_latency([w["p999_us"] for w in windows])
                    result["established_window"] = summary
                if after_first_replies:
                    values = [row[AFTER_FIRST_REPLIES] for row in selected]
                    result["after_first_replies_batches"], result[AFTER_FIRST_REPLIES] = complete_latency(values)
                    for key in ("p999_requests", "p999_with_setup"):
                        result[key] = sum(row[key] for row in selected)
                yield result


def fmt(group, key, precision=0, scale=1):
    data = group[key]
    if not data["n"]:
        return "–"
    # A binary float just above a decimal tie would print 10.05 µs as 10.1 µs.
    mid, lo, hi = [Decimal(str(data[k])) * scale for k in ("median", "q1", "q3")]
    if data["n"] == 1:
        return f"{mid:,.{precision}f}"
    return f"{mid:,.{precision}f} [{lo:,.{precision}f}–{hi:,.{precision}f}]"


def load_core_count(hw):
    groups = sibling_activity.topology(hw)
    return len({groups[cpu] for cpu in hw["load_cpus"]})


def markdown(manifest, cfg, rows, results, control, sample_hash, note="", *, after_first_replies=False):
    hw = cfg["hardware"]
    arms = manifest["arms"]
    tools = manifest["tools"]
    labels = {name: row["label"] for name, row in arms.items()}
    count = cfg["rounds"]
    total = len(rows) * cfg["requests"]
    lines = []

    def line(s=""):
        lines.append(s)

    def table(names):
        line("| " + " | ".join(names) + " |")
        line("| " + " | ".join(["---"] + ["---:"] * (len(names) - 1)) + " |")

    def item(values):
        line("| " + " | ".join(map(str, values)) + " |")

    line("# qq-http " + ("smoke check" if cfg["smoke"] else "private pilot"))
    line()
    block = block_size(arms)
    line(f'{total:,} HTTP/1.1 requests in {len(rows)} batches of {cfg["requests"]:,}. '
         f'Each configuration ran {count} {"round" if count == 1 else "rounds"}.')
    if len(arms) > 1 and not cfg["smoke"]:
        line()
        line(f"Each block of {block} rounds balances positions and immediate predecessors within each configuration. "
             f"In this run {count - count % block} of {count} rounds belong to complete blocks.")
    line()
    if cfg["profile"] == "hot":
        line("Every batch updates one account and one region. The pair and increment change each round. "
             "Both independent atomic counters are hot.")
    else:
        line("oha randomly chooses from the same 54 account and region pairs for every implementation in a round. "
             "Each pair has its own increment. Counter probes recover each observed frequency. "
             "The random draw sequence can differ across batches.")
    compare_mix = cfg["profile"] != "hot" and len(arms) > 1
    if compare_mix:
        line("For each server pair in a round, count how many request bodies would need to change to match "
             "their frequencies. Max unmatched shows the largest count for that server across rounds and peers "
             "with the same number of workers and connections.")
    varied = cfg["profile"] == "varied"
    if varied:
        line("The JSON varies field order, spacing and body size. "
             "Some requests carry extra UTF-8 text or a nested object. "
             "The byte count sums each JSON body's length times its observed frequency. It excludes HTTP headers.")
    line()
    load_cores = load_core_count(hw)
    load_workers = load_worker_count(cfg)
    line(f'{hw["model"]}, Linux {hw["kernel"]}. Each server uses the first CPU in {hw["server_cpus"]} '
         'for one worker and one additional CPU per extra worker. Server workers and the load client '
         f'use separate physical cores. {cfg["oha"]["version"]} uses {load_workers} '
         f'{"worker" if load_workers == 1 else "workers"} on logical CPUs {hw["load_cpus"]} '
         f'across {load_cores} physical '
         f'{"core" if load_cores == 1 else "cores"}. A runtime can also create helper threads.')
    cpus = hw["server_cpus"] + hw["load_cpus"]
    settings = [f'{cpu} {value or "unknown"}' for cpu, value in zip(cpus, hw["governors"], strict=True)]
    line()
    line(f'CPU frequency governors were {", ".join(settings)}.')
    line()
    if note:
        line(note)
        line()
    line("## Throughput and latency")
    line()
    line("Closed-loop batches include connection establishment. Throughput uses the span from the first request "
         "start to the last response completion. Each latency is the complete batch’s zero-based order statistic "
         "at floor(p × N), in microseconds. Cells show the median across batches and the inclusive 25th–75th "
         "percentiles in brackets.")
    line()
    if after_first_replies:
        line("The setup count covers requests with a positive DNS+dialup time among all requests at or above "
             "their batch’s p99.9, including ties. The counts sum across batches. "
             "The last column includes requests that start at or after the latest completion "
             "of a request with recorded connection setup. It uses their full latencies, "
             "including replies that finish after the final request starts. "
             f"It appears only when every batch has at least {MIN_AFTER_FIRST_REPLIES:,} such requests. "
             "Parentheses give the number of qualifying batches.")
        line()
    table(["Server", "Workers", "C", "Requests/s"] + (["JSON bytes/batch"] if varied else []) +
          (["Max unmatched"] if compare_mix else []) + [p + " µs" for p in PERCENTILES] +
          (["With setup / total ≥ p99.9", "p99.9 µs after first replies (n)"] if after_first_replies else []))
    for row in results:
        tail = ([f'{row["p999_with_setup"]:,} / {row["p999_requests"]:,}',
                 f'{fmt(row, AFTER_FIRST_REPLIES, 1)} ({row["after_first_replies_batches"]})']
                if after_first_replies else [])
        item([labels[row["name"]], row["workers"], row["connections"], fmt(row, "rps")] +
             ([fmt(row, "request_body_bytes")] if varied else []) +
             ([f'{row["max_unmatched_requests"]:,}'] if compare_mix else []) +
             [fmt(row, p, 1) for p in PERCENTILES] + tail)
    line()
    paired = [row for row in results if "qq_over_reference" in row]
    if paired:
        line("Divide each qq measurement by the reference in the same round, then take the median and quartiles. "
             "Throughput above 1 means more requests per second for qq. Latency below 1 means lower p99.9 for qq.")
        line()
        table(["Reference", "Workers", "C", "Max unmatched vs qq", "Requests/s ratio", "p99.9 ratio"] +
              (["Window requests/s ratio", "Window p99.9 ratio (pairs)"] if "window_ms" in cfg else []))
        for row in paired:
            ratios = row["qq_over_reference"]
            window = ratios.get("established_window")
            extra = [fmt(window, "rps", 3), f'{fmt(window, "p99.9", 3)} ({window["p999_batches"]})'] if window else []
            item([labels[row["name"]], row["workers"], row["connections"], f'{ratios["max_unmatched_requests"]:,}',
                  fmt(ratios, "rps", 3), fmt(ratios, "p99.9", 3), *extra])
        line()
    if "window_ms" in cfg:
        first, stop = cfg["window_ms"]
        line("## Established-connection window")
        line()
        line(f"The fixed interval is [{first}, {stop}) ms from the load client's clock origin. "
             "Throughput counts replies completed in the interval. Latency includes the full duration "
             "of every request started in the interval, even if its reply extends past the end. "
             "Every batch must begin the interval after the recorded connecting replies and finish it "
             "and its selected replies before the earliest possible drain.")
        line()
        line(f"The p99.9 is shown when all batches have at least {WINDOW_MIN_STARTS:,} starts. "
             "Parentheses give the number of qualifying batches. The client is closed loop.")
        line()
        table(["Server", "Workers", "C", "Requests/s", "Starts", "Replies", "p99.9 µs (n)"])
        for row in results:
            window = row["established_window"]
            item([labels[row["name"]], row["workers"], row["connections"], fmt(window, "rps"),
                  fmt(window, "starts"), fmt(window, "completions"),
                  f'{fmt(window, "p999_us", 1)} ({window["p999_batches"]})'])
        line()
    line("## Connections and memory")
    line()
    line("The generator starts clients without a synchronized barrier. In flight is summed request duration "
         "divided by batch span. Startup counts requests that began before every connection had returned its "
         "first response. The last dial column gives the longest individual DNS plus connect duration.")
    line()
    line("The launcher reads VmHWM and a final smaps_rollup RSS snapshot from the server after the counter checks. "
         "It also records the wait4 peak on exit. Both peak estimates can undercount resident pages. "
         "Each memory column shows KiB and the number of positive readings.")
    memory = rss_checks(rows)
    for field in PEAK_RSS:
        missing = memory[field]["missing"]
        lower = memory[field]["below_final_rss"]
        line()
        line(f'Of {len(rows)} batches, {missing} lacked a {RSS[field]} reading '
             f'and {lower} reported a value below the final RSS snapshot.')
    if not peak_rss_consistent(memory):
        line()
        line("These readings cannot support a peak RSS ranking. End RSS measures only the final snapshot.")
    line()
    table(["Server", "Workers", "C", "In flight", "Startup %", "First replies ms", "Longest dial ms",
           *(f"{title} KiB (n)" for title in RSS.values())])
    for row in results:
        item([labels[row["name"]], row["workers"], row["connections"], fmt(row, "avg_inflight", 1),
              fmt(row, "startup_fraction", 2, 100), fmt(row, "first_wave_ms", 2), fmt(row, "max_dial_ms", 2)] +
             [f'{fmt(row, k)} ({row[k]["n"]})' for k in RSS])
    line()
    if cfg.get("client_usage"):
        line("## Load client")
        line()
        line("Client wall time includes process startup and CSV output. CPU use is user and system time divided "
             "by wall time and the number of logical load CPUs. Averages can hide periods at capacity.")
        line()
        table(["Server", "Workers", "C", "Client wall ms", "Client CPU %"])
        for row in results:
            item([labels[row["name"]], row["workers"], row["connections"], fmt(row, "client_wall_ms", 2),
                  fmt(row, "client_cpu_percent", 2)])
        line()
    line("## Build and source")
    line()
    line("Build time is one observation with dependencies already available. The source token counts use "
         "o200k_base. The common test file is counted separately for every implementation. Executable sizes "
         "and hashes are measured after stripping.")
    line()
    table(["Server", "Build ms", "Bytes", "prod_o200k", "test_o200k", "qq_pretty_prod_o200k", "Binary SHA-256"])
    for row in arms.values():
        duration = "reused" if "reference_build" in row else f'{row["compile_ms"]:,.1f}'
        item([row["label"], duration, f'{row["stripped_bytes"]:,}', row["prod_o200k"],
              row["test_o200k"], row["qq_pretty_prod_o200k"] or "–", '`' + row["binary_sha256"] + '`'])
    line()
    for name, arm in arms.items():
        line(f'- {labels[name]} was built with `{" ".join(arm["build"])}`.')
        if ref := arm.get("reference_build"):
            line(f'  - Reused from build manifest `{ref["manifest_sha256"]}`. '
                 f'The original build manifest digest is `{ref["origin_manifest_sha256"]}`.')
        for path, sha in arm["files"].items():
            line(f'  - `{path}` has SHA-256 `{sha}`.')
    line()
    base = manifest["base_commit"]
    revision = f"The source checkout is `{base}`." if base else "Source archive has no Git revision."
    line(f'{revision} The build manifest SHA-256 is `{cfg["build"]}`.')
    line()
    if "qq" in tools:
        qq, safety = tools["qq"], tools["qq"]["safety"]
        root = "root_extern" if "root_extern" in safety else "extern"
        line(f'qq receipt source SHA-256 is `{qq["source_sha256"]}`. The root reports '
             f'{safety["root_unsafe_blocks"]} trust blocks and {safety["root_uses_mem"]} memory effects. '
             f'The compiler reports `{root} = {safety[root]}` and {safety["reachable_trust_count"]} '
             "reachable trust sites including the standard library.")
        line()
        if qq.get("revision"):
            line(f'The recorded compiler revision is `{qq["revision"]}`.')
            line()
    for name, rec in {**tools, "oha": cfg["oha"]}.items():
        if "sha256" in rec:
            line(f'- {name} runs `{rec["version"]}`, SHA-256 `{rec["sha256"]}`.')
    for name, rec in tools.get("archives", {}).items():
        line(f'- `{name}.a` version {rec["version"]} has SHA-256 `{rec["sha256"]}`.')
    line()
    line("The checks compare pipelined replies byte for byte up to the 1,024-byte body limit. "
         "For 1,025 bytes they accept HTTP 400 or 413 and check that neither counter changed.")
    line()
    if "control_requests" in cfg:
        line("Before timing, the driver sends each of the "
             f'{cfg["control_requests"]:,} prepared request bodies once, in sequence, to a fresh server '
             "for each implementation and worker count. It checks the exact reply bytes.")
        line()
    line("The timed batches check HTTP status, positive body lengths and total response bytes against counter probes.")
    line()
    line(f'Control digest `{control}`. Sample log SHA-256 `{sample_hash}`.')
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--json", action="store_true", help="show JSON statistics and comparison status")
    parser.add_argument("--after-first-replies", action="store_true",
                        help="count connections opened in the p99.9 tail and show p99.9 for requests starting "
                             "at or after the latest completion "
                             "of a request with recorded connection setup, including replies during batch drain")
    parser.add_argument("--require-isolation", action="store_true",
                        help="require a balanced full comparison with server VmHWM and verified sibling observations")
    parser.add_argument("--pause-file", type=Path)
    args = parser.parse_args()
    build, out = args.build, args.out
    # Keep the completion record that preceded the settings read through final formatting.
    final = read(out / "complete.json")
    cfg = read_settings(out)
    if sibling_activity.CLOCK_TICKS in cfg:
        # Runtime records identify linked libraries separately from the load generator executable.
        client = cfg.get("oha")
        require(isinstance(client, dict) and isinstance(client.get("version"), str) and client["version"].strip()
                and is_sha256(client.get("sha256")), "HTTP replay requires a load generator version and SHA-256")
    require(cfg["build"] == digest(build / "build.json"), "build manifest changed")
    manifest = read(build / "build.json")
    require("qq" in manifest["arms"], "an HTTP comparison requires a qq server")
    if cfg["smoke"] is True:
        require((cfg["rounds"], cfg["requests"]) == (1, 12_000), "expected one smoke round of 12,000 requests")
    else:
        require(cfg["smoke"] is False and cfg["rounds"] >= 9 and cfg["requests"] >= 100_000,
                "HTTP comparisons require at least nine rounds of 100,000 requests")
    verify(build, manifest)
    names = list(manifest["arms"])
    block = block_size(names)
    balanced = cfg["rounds"] % block == 0
    full = not cfg["smoke"] and len(names) > 1 and balanced
    if args.require_isolation:
        sibling_activity.require_comparison(cfg, full)
    if "runtime" in cfg:
        validate_runtime(cfg["runtime"], (*names, "measure", "oha"))
    else:
        require(not args.require_isolation, "HTTP comparison requires recorded runtime libraries and launch settings")
        full = False
    jobs = list(schedule(names, cfg["connections"], cfg["workers"], cfg["rounds"]))
    require(identity_json(final) == identity_json(seal(out, len(jobs))), "completion record mismatch")
    controls = verify_controls(out, names, cfg["workers"])
    rows = verify_rows(out, cfg, manifest, jobs, full=True, pause=args.pause_file,
                       after_first_replies=args.after_first_replies, sample_hash=final["samples"])
    cpu, note, memory_complete = check_isolation(parser, cfg, rows, required=args.require_isolation)
    qualified = full and cpu != "missing" and memory_complete
    results = list(summarize(manifest, cfg, rows, after_first_replies=args.after_first_replies, paired=qualified))
    if args.json:
        status = "smoke" if cfg["smoke"] else "pilot"
        if qualified:
            status = "qualified"
        hw = cfg["hardware"]
        comparison = dict(status=status, profile=cfg["profile"], rounds=cfg["rounds"], requests=cfg["requests"],
                          servers=len(names), block_size=block, balanced=balanced, cpu_isolation=cpu,
                          load_cpus=hw["load_cpus"], load_workers=load_worker_count(cfg),
                          load_physical_cores=load_core_count(hw),
                          peak_rss_consistent=peak_rss_consistent(rss_checks(rows)))
        if "window_ms" in cfg:
            comparison["window_ms"] = cfg["window_ms"]
        data = [dict(row, server_cpus=hw["server_cpus"][:row["workers"]], comparison=comparison) for row in results]
        text = json.dumps(data, sort_keys=True) + "\n"
    else:
        text = markdown(manifest, cfg, rows, results, next(iter(controls.values())), final["samples"], note,
                        after_first_replies=args.after_first_replies)
    verify(build, manifest)
    check_run_files(build, out, manifest, cfg, controls, rows, final)
    require(identity_json(final) == identity_json(read(out / "complete.json")), "completion record changed")
    print(text, end="")


if __name__ == "__main__":
    main()
