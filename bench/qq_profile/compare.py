"""Compare full captures before ranking drops records or stacks."""
from collections import Counter

if __package__:
    from . import build, events, report
else:
    import build
    import events
    import report


def _delta(before, after):
    return dict(before=before, after=after, delta=after-before)


def _source(f):
    return f.get("file") or "", f["name"]


def _duplicates(frames):
    names = Counter(_source(f) for f in frames.values() if f.get("file"))
    return {name for name, occurrences in names.items() if occurrences > 1}


def _identities(frames, duplicates, same_binary, focus):
    # Compiler-generated numeric names and image offsets are local to one build.
    keys = {}
    for key, frame in frames.items():
        file, name = _source(frame)
        if file and (name != frame.get("symbol", key) or not name.startswith("qqf_")):
            line = frame.get("line", 0) if (file, name) in duplicates else 0
            col = frame.get("column", 0) if line else 0
            keys[key] = file, name, line, col, ""
        elif not same_binary and (key.startswith("qqf_") or "image_start" in frame or "alias_count" in frame):
            keys[key] = "", "[unresolved or shared]", 0, 0, ""
        else:
            keys[key] = "", name, 0, 0, frame.get("image", "")
    matched = {keys[k] for k, frame in frames.items() if focus in report.label(frame) or focus in k}
    return keys, matched


def _counts(profile, duplicates, same_binary, focus):
    keys, matched = _identities(profile["frames"], duplicates, same_binary, focus)
    own, inclusive = Counter(), Counter()
    for stack, n in profile["stacks"]:
        own[keys[stack[-1]]] += n
        for ident in {keys[k] for k in stack}:
            inclusive[ident] += n
    return own, inclusive, matched


def _requests(before, after, duplicates, same, focus, top):
    def totals(records):
        keys, matches = _identities(records, duplicates, same, focus)
        counts = {field: Counter() for field in build.COUNTERS}
        for key, row in records.items():
            for field in build.COUNTERS:
                counts[field][keys[key]] += row[field]
        return counts, matches

    a, ma = totals(before["records"])
    b, mb = totals(after["records"])

    def weight(key):
        return (-abs(b["requested_bytes"][key]-a["requested_bytes"][key]),
                -abs(b["calls"][key]-a["calls"][key]), key)

    rows = []
    for key in sorted(ma | mb, key=weight)[:top]:
        file, name, line, column, image = key
        fields = {field: _delta(a[field][key], b[field][key]) for field in build.COUNTERS}
        rows.append(dict(name=name, file=file, line=line, column=column, image=image, **fields))
    return rows


def compare(before, after, top, focus=""):
    warnings = ["One run per capture. Run-to-run variance is unknown."]
    for side, p in (("before", before), ("after", after)):
        if p["method"] in events.ALLOCATION_METHODS:
            events.validate(p)
            summary = p
        else:
            build.validate(p)
            # Validate every weight and native site before matching identities.
            summary = report.rank(p, 1)
        warnings.extend(f"{side} {s}" for s in summary["warnings"])
    for key in ("method", "unit", "machine", "interval_ms", "requested_seconds", "instrument"):
        if before.get(key) != after.get(key):
            raise ValueError(f"different {key} in these captures, use matching profile settings")
    for key in ("target", "flags"):
        if before["build"][key] != after["build"][key]:
            raise ValueError(f"different build {key}, use matching profile settings")
    a, b = before["run"], after["run"]
    diagnostic = before["method"] in events.ALLOCATION_METHODS
    if not diagnostic and min(before["samples"], after["samples"]) < 100:
        warnings.append("Few samples. Small differences can change with one observation.")
    output = (a["stdout_bytes"], a["stdout_sha256"]) == (b["stdout_bytes"], b["stdout_sha256"])
    if not output:
        raise ValueError("program output differs, compare runs with identical stdout")
    for key in ("source_sha256", "compiler_sha256", "clang_sha256"):
        if before["build"].get(key) != after["build"].get(key):
            warnings.append(f"Different build {key}.")
    run = {k: _delta(a[k], b[k]) for k in ("elapsed_ns", "user_ns", "system_ns", "max_rss_bytes")}
    run["cpu_ns"] = _delta(a["user_ns"]+a["system_ns"], b["user_ns"]+b["system_ns"])
    allocations = None
    if "allocations" in before and "allocations" in after:
        allocations = {k: _delta(before["allocations"][k], after["allocations"][k]) for k in build.COUNTERS}
        warnings.append("Both runs include diagnostic instrumentation.")
    elif "allocations" in before or "allocations" in after:
        raise ValueError("different allocation instrumentation, use matching profile settings")
    table = "records" if diagnostic else "frames"
    duplicates = _duplicates(before[table]) | _duplicates(after[table])
    same = before["build"]["artifact_sha256"] == after["build"]["artifact_sha256"]
    result = dict(schema="qq.profile.compare.v1", method=before["method"], unit=before["unit"],
                  samples=None, stdout_equal=output, run=run, allocations=allocations,
                  before=before["build"], after=after["build"], stdout_sha256=a["stdout_sha256"],
                  variance=None, warnings=warnings)
    if diagnostic:
        result["hotspots"] = _requests(before, after, duplicates, same, focus, top)
        return result
    na, nb = before["samples"], after["samples"]
    sa, ia, ma = _counts(before, duplicates, same, focus)
    sb, ib, mb = _counts(after, duplicates, same, focus)

    def weight(k):
        # Use the common denominator for sorting, even if displayed changes round to zero.
        return (-abs(sb[k]*na-sa[k]*nb), -abs(ib[k]*na-ia[k]*nb), k)

    def change(x, y):
        return dict(_delta(x, y), delta_pp=100*(y*na-x*nb)/(na*nb))

    rows = []
    for k in sorted((ia.keys() | ib.keys()) & (ma | mb), key=weight)[:top]:
        file, name, line, column, image = k
        rows.append(dict(name=name, file=file, line=line, column=column, image=image,
                         self=change(sa[k], sb[k]), inclusive=change(ia[k], ib[k])))
    result.update(samples=_delta(na, nb), hotspots=rows)
    return result


def display(result):
    samples = result["samples"]
    suffix = f'   {samples["before"]} → {samples["after"]} samples' if samples else ""
    print(f'{result["method"]}   after minus before{suffix}')
    for k, v in {**result["run"], **(result["allocations"] or {})}.items():
        print(f'{k:<20} {v["before"]} → {v["after"]}   {v["delta"]:+}')
    print("   self pp    incl pp   function" if samples else
          "       calls       alloc   realloc     delta bytes   function")
    for row in result["hotspots"]:
        if samples:
            print(f'{row["self"]["delta_pp"]:+10.3f} {row["inclusive"]["delta_pp"]:+10.3f}   {report.label(row)}')
        else:
            print(f'{row["calls"]["delta"]:+12} {row["alloc_calls"]["delta"]:+11} {row["realloc_calls"]["delta"]:+9} '
                  f'{row["requested_bytes"]["delta"]:+15}   {report.label(row)}')
    for message in result["warnings"]:
        print(f"Warning   {message}")
