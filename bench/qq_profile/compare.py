"""Compare full captures before ranking drops records or stacks."""
import re
from collections import Counter

if __package__:
    from . import build, events, report
else:
    import build
    import events
    import report


_BRIDGE = re.compile(r"__erased\$h[0-9a-f]{64}\.(?:__invoke\$|close)|__read_callback\$h[0-9a-f]{64}")
DIAGNOSTIC_METHODS = (*events.ALLOCATION_METHODS, "c11.events")


def _delta(before, after):
    return dict(before=before, after=after, delta=after-before)


def _source(f, same):
    name = f["name"]
    # ELF appends the local function number to generic and colliding symbols.
    # Keep the type arguments and preserve the full symbol within one artifact.
    if not same and f.get("file") and "image_start" in f and name == f.get("symbol"):
        stem, _, number = name.rpartition("$")
        if stem and number.isascii() and number.isdecimal():
            name = stem
    return f.get("file") or "", name


def _duplicates(frames, same):
    names = Counter(_source(f, same) for f in frames.values() if f.get("file"))
    return {name for name, occurrences in names.items() if occurrences > 1}


def _identities(profile, duplicates, same_binary, focus, local):
    counters = profile["method"] in DIAGNOSTIC_METHODS
    frames = profile["records" if counters else "frames"]
    elf = profile["unit"] == "cpu_samples"
    direct = profile["method"] == build.DIRECT_ALLOCATIONS
    keys = {}
    for key, frame in frames.items():
        file, name = _source(frame, same_binary)
        bridge = not file and (elf or direct) and _BRIDGE.fullmatch(name)
        if local is not None and (counters or file):
            # Several generated helpers can share a source location. Keep the ID for the same binary.
            symbol = key if counters else frame["symbol"]
            row = file, name, frame.get("line", 0), frame.get("column", 0), "", symbol
            keys[key] = local.setdefault(symbol, row)
        elif file and (elf or name != frame.get("symbol", key) or not name.startswith("qqf_")):
            line = frame.get("line", 0) if (file, name) in duplicates else 0
            col = frame.get("column", 0) if line else 0
            keys[key] = file, name, line, col, ""
        elif (elf and frame.get("runtime") or direct and bridge or
              elf and bridge and frame.get("image_start") and not frame.get("alias_count") and
              name == frame.get("symbol")):
            keys[key] = "", name, 0, 0, frame.get("image", "")
        elif not same_binary and (bridge or key.startswith("qqf_") or elf and name in report.RUNTIME or
                                  "image_start" in frame or "alias_count" in frame):
            keys[key] = "", "[unresolved or shared]", 0, 0, ""
        else:
            keys[key] = "", name, 0, 0, frame.get("image", "")
    matched = {keys[k] for k, frame in frames.items() if focus in report.label(frame) or focus in k}
    return keys, matched


def _row(key, **fields):
    file, name, line, column, image = key[:5]
    if len(key) == 6:
        fields["id"] = key[5]
    return dict(name=name, file=file, line=line, column=column, image=image, **fields)


_COVERAGE = ("source_samples", "source_leaf_samples")


def _counts(profile, identities):
    keys, matched = identities
    own, inclusive = Counter(), Counter()
    for stack, n in profile["stacks"]:
        own[keys[stack[-1]]] += n
        for ident in {keys[k] for k in stack}:
            inclusive[ident] += n
    return own, inclusive, matched


def _requests(before, after, left, right, top):
    fields = (*build.COUNTERS, *events.TIMERS) if before["method"] == "c11.events" else build.COUNTERS

    def totals(records, identities):
        keys, matches = identities
        counts = {field: Counter() for field in fields}
        for key, row in records.items():
            for field in fields:
                counts[field][keys[key]] += row[field]
        return counts, matches

    a, ma = totals(before["records"], left)
    b, mb = totals(after["records"], right)

    def weight(key):
        priority = (("self_ns", "inclusive_ns", "requested_bytes", "calls") if before["method"] == "c11.events"
                    else ("requested_bytes", "calls", "alloc_calls", "realloc_calls"))
        return tuple(-abs(b[k][key]-a[k][key]) for k in priority), key

    rows = []
    for key in sorted(ma | mb, key=weight)[:top]:
        rows.append(_row(key, **{field: _delta(a[field][key], b[field][key]) for field in fields}))
    return rows


class OutputMismatch(ValueError):
    """Both captures are valid but the programs produced different stdout."""


def compare(before, after, top, focus=""):
    warnings = ["One run per capture. Run-to-run variance is unknown."]
    possible = []
    coverage = {k: [] for k in _COVERAGE}
    for side, p in (("before", before), ("after", after)):
        if p["method"] in DIAGNOSTIC_METHODS:
            events.validate(p)
            summary = p
        else:
            build.validate(p)
            # Validate every weight and native site before matching identities.
            summary = report.rank(p, 1, focus, comparison=True)
            for k in coverage:
                coverage[k].append(summary[k])
            if focus:
                possible.append(summary["possible_shared_samples"])
        warnings.extend(f"{side} {s}" for s in summary["warnings"])
    for key in ("method", "unit", "machine", "interval_ms", "requested_seconds", "instrument"):
        if before.get(key) != after.get(key):
            raise ValueError(f"different {key} in these captures, use matching profile settings")
    for key in ("target", "flags"):
        if before["build"][key] != after["build"][key]:
            raise ValueError(f"different build {key}, use matching profile settings")
    has_allocations = "allocations" in before
    if has_allocations != ("allocations" in after):
        raise ValueError("different allocation instrumentation, use matching profile settings")
    a, b = before["run"], after["run"]
    diagnostic = before["method"] in DIAGNOSTIC_METHODS
    if not diagnostic and min(before["samples"], after["samples"]) < 100:
        warnings.append("Few samples. Small differences can change with one observation.")
    output = (a["stdout_bytes"], a["stdout_sha256"]) == (b["stdout_bytes"], b["stdout_sha256"])
    if not output:
        raise OutputMismatch("program output differs, compare runs with identical stdout")
    for key in ("source_sha256", "compiler_sha256", "clang_sha256"):
        if before["build"].get(key) != after["build"].get(key):
            warnings.append(f"Different build {key}.")
    run = {k: _delta(a[k], b[k]) for k in ("elapsed_ns", "user_ns", "system_ns", "max_rss_bytes")}
    run["cpu_ns"] = _delta(a["user_ns"]+a["system_ns"], b["user_ns"]+b["system_ns"])
    allocations = None
    if has_allocations:
        allocations = {k: _delta(before["allocations"][k], after["allocations"][k]) for k in build.COUNTERS}
        warnings.append("Both runs include diagnostic instrumentation.")
    table = "records" if diagnostic else "frames"
    same = before["build"]["artifact_sha256"] == after["build"]["artifact_sha256"]
    local = {} if same and before["unit"] != "cpu_samples" else None
    duplicates = set() if local is not None else _duplicates(before[table], same) | _duplicates(after[table], same)
    left = _identities(before, duplicates, same, focus, local)
    right = _identities(after, duplicates, same, focus, local)
    result = dict(schema="qq.profile.compare.v1", method=before["method"], unit=before["unit"],
                  samples=None, stdout_equal=output, run=run, allocations=allocations,
                  before=before["build"], after=after["build"], stdout_sha256=a["stdout_sha256"],
                  variance=None, warnings=warnings)
    if diagnostic:
        if before["method"] == events.LIVE:
            # Peaks can occur at different times. Only compare the observed whole-run values.
            result["heap"] = {k: _delta(before["heap"][k], after["heap"][k]) for k in events.HEAP}
        result["hotspots"] = _requests(before, after, left, right, top)
        return result
    if before["method"] == "macos.sample":
        result["sample_uuid_verified"] = dict(before=before["sample_uuid_verified"],
                                              after=after["sample_uuid_verified"])
    if focus:
        result["possible_shared_samples"] = _delta(*possible)
    na, nb = before["samples"], after["samples"]
    sa, ia, ma = _counts(before, left)
    sb, ib, mb = _counts(after, right)

    def weight(k):
        # Use the common denominator for sorting, even if displayed changes round to zero.
        return (-abs(sb[k]*na-sa[k]*nb), -abs(ib[k]*na-ia[k]*nb), k)

    def change(x, y):
        return dict(_delta(x, y), delta_pp=100*(y*na-x*nb)/(na*nb))

    for k, counts in coverage.items():
        result[k] = change(*counts)
    rows = []
    for k in sorted((ia.keys() | ib.keys()) & (ma | mb), key=weight)[:top]:
        rows.append(_row(k, self=change(sa[k], sb[k]), inclusive=change(ia[k], ib[k])))
    result.update(samples=_delta(na, nb), hotspots=rows)
    return result


def display(result):
    samples = result["samples"]
    suffix = f'   {samples["before"]} → {samples["after"]} samples' if samples else ""
    print(f'{result["method"]}   after minus before{suffix}')
    metrics = {**result["run"], **(result["allocations"] or {}), **result.get("heap", {})}
    shared = result.get("possible_shared_samples")
    if shared and (shared["before"] or shared["after"]):
        metrics["possible_shared_samples"] = shared
    if samples:
        metrics.update((k, result[k]) for k in _COVERAGE)
    for k, v in metrics.items():
        pp = f'   {v["delta_pp"]:.3f} pp' if "delta_pp" in v else ""
        print(f'{k:<20} {v["before"]} → {v["after"]}   {v["delta"]:+}{pp}')
    if samples:
        print("   self pp    incl pp   function")
    elif result["method"] == "c11.events":
        print("  delta calls   delta self ns   delta incl ns     delta bytes   function")
    else:
        print("       calls       alloc   realloc     delta bytes   function")
    for row in result["hotspots"]:
        tag = f' [{row["id"]}]' if "id" in row else ""
        if samples:
            print(f'{row["self"]["delta_pp"]:+10.3f} {row["inclusive"]["delta_pp"]:+10.3f}   {report.label(row)}{tag}')
        elif result["method"] == "c11.events":
            print(f'{row["calls"]["delta"]:+13} {row["self_ns"]["delta"]:+15} {row["inclusive_ns"]["delta"]:+15} '
                  f'{row["requested_bytes"]["delta"]:+15}   {report.label(row)}{tag}')
        else:
            print(f'{row["calls"]["delta"]:+12} {row["alloc_calls"]["delta"]:+11} {row["realloc_calls"]["delta"]:+9} '
                  f'{row["requested_bytes"]["delta"]:+15}   {report.label(row)}{tag}')
    for message in result["warnings"]:
        print(f"Warning   {message}")
