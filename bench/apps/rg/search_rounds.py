"""Validate search sample metrics and the order of saved CPU observations."""

import json
import tempfile
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from statistics import median, quantiles

from apps.flagship import digest, identity_json, order, parse_build_json, valid_rss
import isolation


def write_rows(dest, rows, *, indent=None, inputs=None):
    out = tempfile.NamedTemporaryFile("w", dir=dest.parent, delete=False)
    temp = Path(out.name)
    try:
        with out:
            out.writelines(json.dumps(row, indent=indent) + "\n" for row in rows)
        # Recheck the exact bytes used for the summary after serialization, before publication.
        for path, expected in (inputs or {}).items():
            if digest(path) != expected:
                raise ValueError(f"Search input changed during report: {path}")
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)


def log_digests(directory):
    # A failed directory listing must not look like a fresh run.
    return {path: digest(path) for path in directory.iterdir() if path.name.endswith(".jsonl")}


def valid_usage(value):
    # Linux x86-64 wait4 returns each rusage counter as a signed long.
    return type(value) is int and 0 <= value < 1 << 63


def validate_memory(memory, programs, host, path):
    if (not isinstance(memory, dict) or memory.keys() != set(programs)
            or any(not valid_rss(n, host.get("pagesize")) for n in memory.values())):
        raise ValueError(f"Invalid isolated VmHWM readings at {path}")


def validate_sample(data, mode, cache, cache_pages):
    if not isinstance(data, dict) or "peak_kib" not in data:
        raise ValueError("Missing timing, memory or page counts")
    if "vmhwm_kib" in data:
        raise ValueError("Timed samples cannot contain isolated VmHWM readings")
    resident, pages = data.get("resident"), data.get("pages")
    metrics = ("ns", "pages", "resident")
    peak = data["peak_kib"]
    if (any(not isolation.is_u64(data.get(k)) for k in metrics)
            or not valid_usage(data.get("involuntary_switches")) or not valid_usage(data.get("input_blocks"))
            or data["ns"] == 0 or pages == 0 or resident > pages
            or not valid_rss(peak, cache_pages.get("page_size"), limit=1 << 63)):
        raise ValueError("Invalid timing, memory or page counts")
    if pages != cache_pages["full"]:
        raise ValueError(f"Unexpected full-tree page count, got {pages}, expected {cache_pages['full']}")
    # The launcher reports aggregate observations. In the worst case all
    # resident cold pages or missing warm pages belong to the selected tier.
    outside_target = resident if cache == "cold" else pages - resident
    limit = cache_pages[mode] // 100
    if outside_target > limit:
        raise ValueError(f"Failed to establish {cache} page-cache state for {mode}: "
                         f"{outside_target} pages outside target in the full tree, limit {limit}")


def read_rounds(path, cohort, programs, cache_pages, *, inputs=None):
    rows = []
    if path.exists():
        siblings = isolation.siblings(cohort["host"])
        checksum = sha256()
        with path.open("rb") as saved:
            for index, line in enumerate(saved):
                if inputs is not None:
                    checksum.update(line)
                row = read_round(line, path, index, cohort, programs)
                for entry in row["samples"]:
                    validate_sample(entry, row["mode"], row["cache"], cache_pages)
                rows.append(row)
        isolation.validate_windows(rows, siblings)
        if inputs is not None:
            inputs[path] = checksum.hexdigest()
    return rows


def read_round(line, path, index, cohort, programs):
    row = parse_build_json(line)
    problem = f"Inconsistent measurement at {path} round {index}"
    if not isinstance(row, dict):
        raise ValueError(problem)
    mode, query, cache = (row.get(key) for key in ("mode", "query", "cache"))
    samples = row.get("samples")
    if (not all(isinstance(value, str) for value in (mode, query, cache))
            or f"{mode}-{query}-{cache}" != path.stem or mode not in cohort["rounds"]
            or type(row.get("index")) is not int or row["index"] != index
            or identity_json(row.get("cohort")) != identity_json(cohort)
            or not isinstance(samples, list) or len(samples) != len(programs)
            or any(not isinstance(entry, dict) for entry in samples)
            or [s.get("name") for s in samples] != order(programs, index)):
        raise ValueError(problem)
    limit = cohort["rounds"][mode]
    if index >= limit:
        raise ValueError(f"Too many saved rounds in {path}. Expected at most {limit}.")
    if index == 0:
        validate_memory(row.get("vmhwm_kib"), programs, cohort["host"], path)
    elif "vmhwm_kib" in row:
        raise ValueError(f"Unexpected isolated VmHWM readings at {path} round {index}")
    return row


def paired_times(rows):
    """Compare elapsed time within each validated two-program round."""
    first, second = [], []
    for row in rows:
        a, b = row["samples"]
        if a["name"] == "qq":
            first.append(Fraction(a["ns"], b["ns"]))
        else:
            second.append(Fraction(b["ns"], a["ns"]))
    q1, middle, q3 = quantiles(first + second, method="inclusive")
    return dict(q1=float(q1), median=float(middle), q3=float(q3),
                qq_first_median=float(median(first)), qq_second_median=float(median(second)))


def ordered_rounds(cases, host):
    """Check the shared timeline after validating each case in its original file order."""
    # A resumed batch can switch case files between complete rounds. Missing observations impose no order.
    def start(row):
        for sample in row["samples"]:
            observed = sample.get("sibling_counters")
            if observed is not None:
                return observed["window_ns"][0]
        return 0

    rows = sorted((row for case in cases for row in case), key=start)
    isolation.validate_windows(rows, isolation.siblings(host))
    return rows
