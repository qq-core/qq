"""Observe unused Linux hardware threads around an HTTP load command."""

from collections import defaultdict
from contextlib import contextmanager
from time import monotonic_ns

from apps.rg.isolation import (COUNTER_NOTE, MAX_TOPOLOGY_CPUS, PROGRAM_PERCENT, SAMPLE_PERCENT, cpu_group,
                               deltas, is_u64, over_limit, valid_measured_cpus)
from apps.sibling_snapshot import snapshot, window
from .check import require

CLOCK_TICKS = "sibling_clock_ticks"
EVIDENCE = "sibling_counters"


def topology(hw):
    server, load = (hw[key] for key in ("server_cpus", "load_cpus"))
    require(valid_measured_cpus(server) and valid_measured_cpus(load) and set(server).isdisjoint(load),
            "invalid HTTP CPU lists for sibling observations")
    cpus, masks = server + load, hw.get("siblings")
    require(isinstance(masks, list) and len(masks) == len(cpus), "missing HTTP sibling topology")
    groups, owners = {}, {}
    for cpu, mask in zip(cpus, masks, strict=True):
        group = cpu_group(mask, MAX_TOPOLOGY_CPUS)
        require(group and cpu in group, f"invalid sibling topology for CPU {cpu}")
        siblings = frozenset(group)
        for thread in siblings:
            require(owners.setdefault(thread, siblings) == siblings, f"inconsistent sibling topology for CPU {thread}")
        groups[cpu] = siblings
    server_cores = {groups[cpu] for cpu in server}
    require(len(server_cores) == len(server) and server_cores.isdisjoint(groups[cpu] for cpu in load),
            "shared physical core between HTTP server workers or between server and load")
    return groups


def monitored(groups, server, load):
    active = set(server) | set(load)
    return sorted(frozenset().union(*(groups[cpu] for cpu in active)) - active)


@contextmanager
def observe(result, *, cpus):
    before = snapshot(cpus)
    started = monotonic_ns()
    yield
    finished = monotonic_ns()
    result[EVIDENCE] = window(before, started, finished, snapshot(cpus))


def configuration(cfg):
    if CLOCK_TICKS not in cfg:
        return None
    ticks = cfg[CLOCK_TICKS]
    require(is_u64(ticks) and ticks > 0 and cfg.get("client_usage") is True, "invalid HTTP sibling counter settings")
    # Captures with counters always recorded both counts. The CPU mask alone cannot identify the worker count.
    require("load_workers" in cfg and "control_requests" in cfg,
            "HTTP sibling observations require load worker and control request counts")
    return ticks, topology(cfg["hardware"])


def verify_windows(cfg, rows):
    settings = configuration(cfg)
    end, last_counts = 0, {}
    for index, row in enumerate(rows):
        if settings is None:
            require(EVIDENCE not in row, "unexpected HTTP sibling observations")
            continue
        _, groups = settings
        cpus = monitored(groups, row["server_cpus"], row["load_cpus"])
        if not cpus:
            require(EVIDENCE not in row, "unexpected observations for a batch with no idle siblings")
            continue
        evidence = row.get(EVIDENCE)
        require(isinstance(evidence, dict), (index, "missing HTTP sibling observations"))
        points = evidence.get("window_ns")
        require(isinstance(points, list) and len(points) == 6 and all(map(is_u64, points)),
                (index, "invalid HTTP sibling observation timestamps"))
        elapsed = points[3] - points[2]
        # Recover the whole nanoseconds in the CSV. Subtracting timestamps can put a tie just below the limit.
        span = round(row["span_s"] * 1_000_000_000)
        require(0 < span <= row["client_usage"]["wall_ns"] <= elapsed and end <= points[0],
                (index, "HTTP sibling observations do not bracket a nonoverlapping load command"))
        activity = deltas(evidence, cpus, elapsed)
        for cpu in cpus:
            a, b, c, d = evidence["counters"][str(cpu)]
            old_a, old_b = last_counts.get(cpu, (0, 0))
            require(a >= old_a and b >= old_b, (index, cpu, "HTTP sibling counters decreased between batches"))
            last_counts[cpu] = c, d
        end = points[-1]
        yield index, row, span, activity


def assess(cfg, rows):
    totals = defaultdict(dict)
    samples = []
    ticks = cfg.get(CLOCK_TICKS)
    for index, row, span, activity in verify_windows(cfg, rows):
        _, connections, workers, arm = row["id"]
        if bad := over_limit(activity, span, ticks, SAMPLE_PERCENT):
            samples.append(dict(index=index, cpus=bad))
        # Pooling across worker counts or loads can hide interference in one reported result.
        result = f"{arm} workers={workers} connections={connections}"
        for scope in ("all", f"server {arm}", f"{connections} connections", result):
            aggregate = totals[scope]
            for cpu, (busy, runtime) in activity.items():
                total_ns, total_busy, total_runtime = aggregate.get(cpu, (0, 0, 0))
                aggregate[cpu] = (total_ns + span, total_busy + busy, total_runtime + runtime)
    scopes = {}
    for scope, aggregate in totals.items():
        bad = [cpu for cpu, (ns, busy, runtime) in aggregate.items()
               if over_limit({cpu: (busy, runtime)}, ns, ticks, PROGRAM_PERCENT)]
        if bad:
            scopes[scope] = sorted(bad)
    return None if ticks is None else dict(samples_over_limit=samples, groups_over_limit=scopes, observed=bool(totals))


def description(result):
    if not result["observed"]:
        return "The saved topology lists no unused hardware threads on the measured physical cores."
    return (f"Sibling CPU limits are {SAMPLE_PERCENT}% per batch and {PROGRAM_PERCENT}% per aggregate. "
            "Aggregates cover the run, each server, each connection count and each reported configuration. "
            "The denominator is the verified request span. These counters do not verify exclusive CPU placement. "
            + COUNTER_NOTE)


def require_comparison(cfg, full):
    require(full, "sibling admission requires a balanced full HTTP comparison")
    require(configuration(cfg) is not None, "run has no HTTP sibling observations")


def limits(cfg, rows):
    isolation = assess(cfg, rows)
    if isolation is None:
        return "missing", "", {}
    note = description(isolation)
    bad = {key: isolation[key] for key in ("samples_over_limit", "groups_over_limit")}
    if not any(bad.values()):
        return ("passed" if isolation["observed"] else "no_unused_siblings"), note, {}
    if cfg["smoke"]:
        return "exceeded", note + " This smoke exceeded a limit and is for verification only.", {}
    return "exceeded", note, bad
