"""Capture and replay sibling CPU and child input observations for gzip timing."""

import mmap
import os
import platform
import sys
from contextlib import contextmanager
from pathlib import Path
from time import monotonic_ns

from apps import runtime, sibling_snapshot
from apps.rg import isolation as checks

if sys.platform == "linux":
    import resource

REPORT_SCHEMA = 4 if sys.platform == "linux" else 2
EVIDENCE = "sibling_counters"
TOPOLOGY = "sibling_topology"
VERDICT = "cpu_isolation"
SOURCE_FILES = {"gzip-isolation": Path(__file__), "sibling-snapshot": Path(sibling_snapshot.__file__),
                "sibling-checks": Path(checks.__file__)}


def affinity():
    return sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None


def cpu_file(cpu, name):
    try:
        return (Path(f"/sys/devices/system/cpu/cpu{cpu}") / name).read_text().strip()
    except OSError:
        return None


def cpu_model():
    try:
        with open("/proc/cpuinfo", encoding="utf8") as cpuinfo:
            for line in cpuinfo:
                if line.startswith("model name"):
                    return line.partition(":")[2].strip()
    except OSError:
        pass
    return platform.processor() or None


def governors(cpus):
    return [cpu_file(cpu, "cpufreq/scaling_governor") for cpu in cpus] if cpus else None


def host_info(cpus):
    return dict(platform=platform.platform(), cpu_model=cpu_model(), affinity=cpus, governors=governors(cpus),
                pagesize=mmap.PAGESIZE)


def read_topology(cpus):
    if sys.platform != "linux" or not checks.valid_measured_cpus(cpus) or len(cpus) != 1:
        raise ValueError("Strict gzip timing requires Linux and affinity to one CPU")
    topology = dict(cpus=cpus, siblings=[cpu_file(cpus[0], "topology/thread_siblings_list")],
                    clock_ticks=os.sysconf("SC_CLK_TCK"))
    siblings = checks.siblings(topology)
    if siblings is None:
        raise ValueError("Cannot identify sibling CPUs and the Linux clock tick rate")
    return topology, siblings


def placement_check(host):
    scheduler = runtime.driver_scheduler() if sys.platform == "linux" else None

    def check():
        cpus = affinity()
        if cpus != host["affinity"]:
            raise RuntimeError("gzip driver CPU affinity changed")
        if governors(cpus) != host["governors"]:
            raise RuntimeError("CPU governors changed")
        if TOPOLOGY in host and read_topology(cpus)[0] != host[TOPOLOGY]:
            raise RuntimeError("CPU sibling topology changed")
        if scheduler is not None:
            runtime.check_driver_scheduler(scheduler)

    return check


def observed_snapshot(cpus):
    try:
        return sibling_snapshot.snapshot(cpus)
    except (OSError, ValueError):
        return None


def child_blocks():
    # The driver reaps one command at a time. Include executable and library reads.
    return resource.getrusage(resource.RUSAGE_CHILDREN).ru_inblock


def _input_read_issue(results, schema):
    if any("ru_inblock" in sample for sample in results["warmup"]):
        raise ValueError("Unexpected input blocks in gzip memory samples")
    issue = None
    for index, row in enumerate(results["rounds"], 1):
        for sample in row:
            if schema < 3:
                if "ru_inblock" in sample:
                    raise ValueError("Unexpected input blocks in legacy gzip report")
                continue
            blocks = sample.get("ru_inblock")
            if type(blocks) is not int or not 0 <= blocks < 1 << 63:
                raise ValueError("Missing or invalid gzip input blocks")
            if blocks and issue is None:
                issue = f"Round {index} {sample['program']} recorded {blocks} input blocks."
    return issue


@contextmanager
def timing(sample, cpus):
    blocks = child_blocks() if REPORT_SCHEMA >= 3 else None
    before = observed_snapshot(cpus) if cpus else None
    started = monotonic_ns()
    yield
    finished = monotonic_ns()
    sample["wall_ns"] = finished - started
    if cpus:
        after = observed_snapshot(cpus)
        sample[EVIDENCE] = sibling_snapshot.window(before, started, finished, after) if before and after else None
    if blocks is not None:
        sample["ru_inblock"] = child_blocks() - blocks


def assess(results, host):
    rows = results["rounds"]
    if any(EVIDENCE in sample for sample in results["warmup"]):
        raise ValueError("Unexpected sibling counters in gzip memory samples")
    if not isinstance(host, dict) or TOPOLOGY not in host:
        if any(EVIDENCE in sample for row in rows for sample in row):
            raise ValueError("Unexpected gzip sibling counters without topology")
        return None

    topology = host[TOPOLOGY]
    cpus = checks.siblings(topology)
    affinity_mask = host.get("affinity")
    if (cpus is None or not checks.valid_measured_cpus(affinity_mask) or len(affinity_mask) != 1
            or set(topology) != {"cpus", "siblings", "clock_ticks"} or topology["cpus"] != affinity_mask):
        raise ValueError("Invalid saved gzip sibling topology")
    for row in rows:
        if any((EVIDENCE in sample) != bool(cpus) for sample in row):
            raise ValueError("Invalid gzip sibling counter coverage")
    windows = [dict(index=i, samples=[dict(name=s["program"], ns=s["wall_ns"],
                                          sibling_counters=s.get(EVIDENCE)) for s in row])
               for i, row in enumerate(rows)]
    return checks.assess(windows, topology)


def qualified(verdict):
    return verdict is not None and verdict["status"] == "qualified"


def diagnostic(results, schema, verdict, *, required):
    # Older reports could save a summary with missing memory, but never with timed input reads.
    reads = _input_read_issue(results, schema)
    notes = [reads] if reads else []
    check_isolation = required or verdict is not None
    if check_isolation:
        missing = [s["program"] for s in results["warmup"] if s["vmhwm_kib"] is None]
        if missing:
            notes.append(f"Missing isolated VmHWM for {', '.join(missing)}.")
    if notes:
        notes.append("Timing is diagnostic.")
    if check_isolation and not qualified(verdict):
        reason = "No saved gzip sibling observations" if verdict is None else verdict["reason"]
        notes.append(f"Gzip failed the sibling CPU counter checks. {reason}")
    return bool(reads), " ".join(notes) or None
