"""Compare complete recordings. Ranked reports have already discarded stacks."""
from collections import Counter

if __package__:
    from . import build, report
else:
    import build
    import report


def _delta(before, after):
    return dict(before=before, after=after, delta=after-before)


def _source(f):
    return f.get("file") or "", f["name"]


def _duplicates(profile):
    names = Counter(_source(f) for f in profile["frames"].values() if f.get("file"))
    return {name for name, occurrences in names.items() if occurrences > 1}


def _counts(profile, duplicates, same_binary, focus):
    # Compiler-generated numeric names and image offsets are local to one build.
    keys = {}
    for key, frame in profile["frames"].items():
        file, name = _source(frame)
        if file and (name != frame["symbol"] or not name.startswith("qqf_")):
            line = frame["line"] if (file, name) in duplicates else 0
            col = frame.get("column", 0) if line else 0
            keys[key] = file, name, line, col, ""
        elif not same_binary and (key.startswith("qqf_") or "image_start" in frame or "alias_count" in frame):
            keys[key] = "", "[unresolved or shared]", 0, 0, ""
        else:
            keys[key] = "", name, 0, 0, frame["image"]
    own, inclusive = Counter(), Counter()
    matched = {keys[k] for k, frame in profile["frames"].items() if focus in report.label(frame) or focus in k}
    for stack, n in profile["stacks"]:
        own[keys[stack[-1]]] += n
        for ident in {keys[k] for k in stack}:
            inclusive[ident] += n
    return own, inclusive, matched


def compare(before, after, top, focus=""):
    warnings = ["One run per capture. Run-to-run variance is unknown."]
    for side, p in (("before", before), ("after", after)):
        build.validate(p)
        # Validate every weight and native site before matching identities.
        summary = report.rank(p, 1)
        warnings.extend(f"{side} {s}" for s in summary["warnings"])
    for key in ("method", "unit", "machine", "interval_ms", "requested_seconds"):
        if before.get(key) != after.get(key):
            raise ValueError(f"different {key} in these captures, use matching profile settings")
    for key in ("target", "flags"):
        if before["build"][key] != after["build"][key]:
            raise ValueError(f"different build {key}, use matching profile settings")
    a, b = before["run"], after["run"]
    if min(before["samples"], after["samples"]) < 100:
        warnings.append("Few samples. Small differences can change with one observation.")
    output = (a["stdout_bytes"], a["stdout_sha256"]) == (b["stdout_bytes"], b["stdout_sha256"])
    if not output:
        raise ValueError("program output differs, compare runs with identical stdout")
    for key in ("compiler_sha256", "source_sha256"):
        if before["build"][key] != after["build"][key]:
            warnings.append(f"Different build {key}.")
    run = {k: _delta(a[k], b[k]) for k in ("elapsed_ns", "user_ns", "system_ns", "max_rss_bytes")}
    run["cpu_ns"] = _delta(a["user_ns"]+a["system_ns"], b["user_ns"]+b["system_ns"])
    allocations = None
    if "allocations" in before and "allocations" in after:
        allocations = {k: _delta(before["allocations"][k], after["allocations"][k]) for k in build.COUNTERS}
        warnings.append("Both runs include diagnostic instrumentation.")
    elif "allocations" in before or "allocations" in after:
        raise ValueError("different allocation instrumentation, use matching profile settings")
    na, nb = before["samples"], after["samples"]
    duplicates = _duplicates(before) | _duplicates(after)
    same = before["build"]["artifact_sha256"] == after["build"]["artifact_sha256"]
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
    return dict(schema="qq.profile.compare.v1", method=before["method"], unit=before["unit"],
                samples=_delta(na, nb), stdout_equal=output, run=run, allocations=allocations, hotspots=rows,
                before=before["build"], after=after["build"], stdout_sha256=a["stdout_sha256"],
                variance=None, warnings=warnings)


def display(result):
    samples = result["samples"]
    print(f'{result["method"]}   after minus before   {samples["before"]} → {samples["after"]} samples')
    for k, v in {**result["run"], **(result["allocations"] or {})}.items():
        print(f'{k:<20} {v["before"]} → {v["after"]}   {v["delta"]:+}')
    print("   self pp    incl pp   function")
    for row in result["hotspots"]:
        print(f'{row["self"]["delta_pp"]:+10.3f} {row["inclusive"]["delta_pp"]:+10.3f}   {report.label(row)}')
    for message in result["warnings"]:
        print(f"Warning   {message}")
