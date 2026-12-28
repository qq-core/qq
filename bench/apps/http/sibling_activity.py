"""Observe unused Linux hardware threads around an HTTP load command."""

from collections import defaultdict
from contextlib import contextmanager
from math import floor
from pathlib import Path
from time import monotonic_ns

from apps.rg.isolation import (COUNTER_NOTE, MAX_TOPOLOGY_CPUS, PROGRAM_PERCENT, SAMPLE_PERCENT, cpu_group,
                               deltas, is_u64, over_limit, valid_measured_cpus)
from .check import require

CLOCK_TICKS = "sibling_clock_ticks"
EVIDENCE = "sibling_counters"
BUSY_FIELDS = (0, 1, 2, 5, 6, 7)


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


def counters(text, cpus, indices):
    names = {f"cpu{cpu}": cpu for cpu in cpus}
    values = {}
    for line in text.splitlines():
        parts = line.split(maxsplit=max(indices) + 2)
        if not parts or parts[0] not in names:
            continue
        name, *fields = parts
        cpu = names[name]
        require(cpu not in values and len(fields) > max(indices), f"invalid Linux counters for CPU {cpu}")
        row = [fields[i] for i in indices]
        require(all(s.isascii() and s.isdecimal() and len(s) <= 20 for s in row),
                f"invalid Linux counters for CPU {cpu}")
        counts = list(map(int, row))
        value = sum(counts)
        require(is_u64(value), f"Linux counters exceed uint64 for CPU {cpu}")
        values[cpu] = value
    require(values.keys() == set(cpus), "missing Linux sibling counters")
    return values


def snapshot(cpus):
    begin = monotonic_ns()
    cpu_stat = Path("/proc/stat").read_text(encoding="ascii")
    scheduler = Path("/proc/schedstat").read_text(encoding="ascii")
    end = monotonic_ns()
    require(scheduler.partition("\n")[0] in {"version 15", "version 16", "version 17"},
            "unsupported Linux schedstat version for sibling observations")
    busy = counters(cpu_stat, cpus, BUSY_FIELDS)
    runtime = counters(scheduler, cpus, (6,))
    return begin, end, {cpu: [busy[cpu], runtime[cpu]] for cpu in cpus}


@contextmanager
def observe(result, *, cpus):
    before, before_done, start = snapshot(cpus)
    started = monotonic_ns()
    yield
    finished = monotonic_ns()
    after, after_done, stop = snapshot(cpus)
    result[EVIDENCE] = dict(window_ns=[before, before_done, started, finished, after, after_done],
                            counters={str(cpu): start[cpu] + stop[cpu] for cpu in cpus})


def configuration(cfg):
    if CLOCK_TICKS not in cfg:
        return None
    ticks = cfg[CLOCK_TICKS]
    require(is_u64(ticks) and ticks > 0 and cfg.get("client_usage") is True, "invalid HTTP sibling counter settings")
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
        span = floor(row["span_s"] * 1_000_000_000)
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
        _, connections, _, arm = row["id"]
        if bad := over_limit(activity, span, ticks, SAMPLE_PERCENT):
            samples.append(dict(index=index, cpus=bad))
        for scope in ("all", f"server {arm}", f"{connections} connections"):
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
            "The denominator is the verified request span. These counters do not verify exclusive CPU placement. "
            + COUNTER_NOTE)
