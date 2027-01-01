"""Summarize weighted stacks. Percentages always use all recorded thread samples."""
from collections import Counter

SCHEMA = "qq.profile.v1"


# The ELF writer reserves these names for exact runtime ranges without source rows.
RUNTIME = {"__qq_rt_memmove", "__qq_rt_memzero", "__qq_rt_memset", "__qq_rt_str_eq",
           "__qq_rt_arg", "__qq_rt_args_len", "__qq_rt$print_u", "__qq_rt$print_i",
           "__qq_rt_sha256_block", "__qq_rt_crc32_8", "__qq_rt_crc32_32", "__qq_rt_crc32_64", "__qq_rt_crc32_str",
           "__qq_rt_clock_ns", "__qq_rt_clock_ms", "__qq_rt_deadline",
           "__qq_rt_realpath_walk", "__qq_rt_cstr", "__qq_rt_fmt_u64",
           "__qq_rt_read_dir", "__qq_rt_fs_component", "__qq_rt_fs_at",
           "__qq_rt_close", "__qq_rt_open", "__qq_rt_path_kind", "__qq_rt_realpath",
           "__qq_rt_read", "__qq_rt_write", "__qq_rt_alloc", "__qq_rt_free", "__qq_rt_realloc", "__qq_rt_heap_lock"}


def _u64(value):
    return type(value) is int and 0 <= value < 2**64


def label(frame):
    name = frame["name"]
    if frame.get("file"):
        line = f':{frame["line"]}' if frame.get("line") else ""
        return f'{name} ({frame["file"]}{line})'
    if frame.get("image") not in (None, "", "?", "qq-profiled"):
        return f'{frame["image"]}!{name}'
    return name


_ROW_FIELDS = {"id", "self_samples", "inclusive_samples", "focus_samples"}


def _labels(frames, direct):
    names, ranges, images = {}, [], set()
    for key, frame in frames.items():
        if not _ROW_FIELDS.isdisjoint(frame):
            raise ValueError("reserved frame field")
        fields = (key, frame["name"], frame["image"], frame["symbol"])
        if any(not isinstance(s, str) or not s for s in fields):
            raise ValueError("invalid frame identity")
        path, line = frame.get("file"), frame.get("line", 0)
        column = frame.get("column", 0)
        if not _u64(column) or column and not line:
            raise ValueError("invalid source column")
        if not _u64(line) or line and not path:
            raise ValueError("invalid source line")
        if path is not None:
            sym = frame["symbol"]
            if direct:
                valid = ("image_start" in frame and _u64(frame["image_start"])
                         and key == f'{sym}@0x{frame["image_start"]:x}' and line > 0)
            else:
                valid = sym.startswith("qqf_") and sym[4:].isdigit() and key.split("@", 1)[0] == sym
            if not isinstance(path, str) or not path or not valid:
                raise ValueError("source assigned to an unrecognized frame")
        if "image_start" in frame or "image_end" in frame:
            lo, hi = frame.get("image_start"), frame.get("image_end")
            if not _u64(lo) or not _u64(hi) or not 0 < lo < hi:
                raise ValueError("invalid native address range")
            ranges.append((lo, hi))
        if "runtime" in frame:
            name = frame["name"]
            if (frame["runtime"] is not True or not direct or path is not None or "alias_count" in frame
                    or name != frame["symbol"] or name not in RUNTIME or "image_start" not in frame
                    or key != f'{name}@0x{frame["image_start"]:x}'):
                raise ValueError("invalid runtime frame")
        if path is not None or "image_start" in frame:
            images.add(frame["image"])
        names[key] = label(frame)
    if len(images) > 1:
        raise ValueError("conflicting executable images")
    ranges.sort()
    if any(b > c for (_, b), (c, _) in zip(ranges, ranges[1:])):
        raise ValueError("overlapping native address ranges")
    return names


def _sites(profile, keys, top):
    frames, stacks = profile["frames"], profile["stacks"]
    counts, accounted = Counter(), Counter()
    grouped = 0
    located = set()
    for i, pc, n in profile.get("leaf_sites", []):
        if (not _u64(i) or i >= len(stacks) or not _u64(n) or not n):
            raise ValueError("invalid native leaf site")
        path, weight = stacks[i]
        key = path[-1]
        frame = frames[key]
        start, end = frame.get("image_start"), frame.get("image_end")
        if (start is None
                or pc is not None and (not _u64(pc) or not start <= pc < end)):
            raise ValueError("invalid native address range")
        accounted[i] += n
        if pc is not None:
            located.add(pc)
        if not keys.isdisjoint(path):
            if pc is None:
                grouped += n
            else:
                counts[key, pc] += n
    for i, (path, weight) in enumerate(stacks):
        frame = frames[path[-1]]
        if "image_start" in frame and accounted[i] != weight:
            raise ValueError("native leaf counts disagree with stack")
    lines = {}
    for pc, file, line in profile.get("pc_lines", []):
        if (not _u64(pc) or pc not in located or pc in lines or
                not isinstance(file, str) or not file or not _u64(line) or not line):
            raise ValueError("invalid instruction location")
        lines[pc] = dict(file=file, line=line)
    hottest = sorted(counts, key=lambda x: (-counts[x], x))[:top]
    return dict(located_samples=sum(counts.values()), grouped_samples=grouped,
                sites=[dict(id=k, name=label(frames[k]), image_offset=pc,
                            symbol_offset=pc-frames[k]["image_start"], self_samples=counts[k, pc],
                            **lines.get(pc, {}))
                       for k, pc in hottest])


UNMAPPED = "[unmapped]"
AMBIGUOUS = "[ambiguous]"


def symbol_only(profile):
    return profile["method"] == "macos.sample" and profile["build"]["target"] == "aarch64"


def rank(profile, top, focus="", folded=None, *, comparison=False, callers_in=""):
    direct = profile["method"] in ("linux.perf", "linux.sigprof")
    if profile["schema"] != SCHEMA or profile["unit"] != ("cpu_samples" if direct else "thread_samples"):
        raise ValueError("unrecognized profile schema or unit")
    if (any(not _u64(profile.get(k)) or not profile[k] for k in ("samples", "threads", "interval_ms"))
            or profile["threads"] > profile["samples"]):
        raise ValueError("invalid sample count, thread count or interval")
    frames = profile["frames"]
    if symbol_only(profile) and (
            profile.get("pc_lines") or
            any(field in frame for frame in frames.values() for field in ("file", "line", "column")) or
            any(field in alias for aliases in profile.get("shared_symbols", {}).values()
                for alias in aliases for field in ("file", "line", "column"))):
        raise ValueError("direct macOS captures have no source locations")
    labels = _labels(frames, direct)
    keys = {key for key, value in labels.items() if focus in value or focus in key}
    mapped = {k for k, frame in frames.items() if frame.get("file")
              and frame.get("line", 0) > 0}
    unresolved = {k for k in frames if k not in mapped and
                  (k.startswith("qqf_") or direct and k in (UNMAPPED, AMBIGUOUS))}
    shared = {k for k in frames if "alias_count" in frames[k]}
    if set(profile.get("shared_symbols", {})) != shared:
        raise ValueError("inconsistent shared native symbols")
    ambiguous = set()
    for key in shared:
        aliases = profile["shared_symbols"][key]
        if (type(frames[key]["alias_count"]) is not int or key in mapped
                or len(aliases) < 2 or len(aliases) != frames[key]["alias_count"]
                or len({a["symbol"] for a in aliases}) != len(aliases)):
            raise ValueError("ambiguous native symbol attribution")
        for a in aliases:
            if (any(not isinstance(a[field], str) or not a[field] for field in ("symbol", "name") if field in a)
                    or a.get("file") is not None and (not isinstance(a["file"], str) or not a["file"])
                    or not _u64(a.get("line", 0))):
                raise ValueError("invalid shared symbol metadata")
        if focus and any(focus in a["symbol"] or focus in a.get("name", "")
                         or focus in (a.get("file") or "") for a in aliases):
            ambiguous.add(key)
    own, inclusive, paths = Counter(), Counter(), Counter()
    total = matched = folded_samples = possible = 0
    sources = leaves = unknown = empty = 0
    for stack, n in profile["stacks"]:
        if (not _u64(n) or not n or not isinstance(stack, list) or not stack
                or any(k not in frames for k in stack) or len(stack) > 1 and "[no stack]" in stack):
            raise ValueError("invalid stack or weight")
        total += n
        if not mapped.isdisjoint(stack):
            sources += n
        if stack[-1] in mapped:
            leaves += n
        if not shared.isdisjoint(stack):
            folded_samples += n
        if not unresolved.isdisjoint(stack):
            unknown += n
        if stack == ["[no stack]"]:
            empty += n
        if keys.isdisjoint(stack):
            if not ambiguous.isdisjoint(stack):
                possible += n
            continue
        matched += n
        path = tuple(stack)
        paths[path] += n
        own[path[-1]] += n
        # A recursive stack contributes once to a function's inclusive cost.
        for key in set(path):
            inclusive[key] += n
    if not total or total != profile["samples"]:
        raise ValueError("stack weights disagree with sample count")

    def ranked(counts, allowed):
        names = sorted((k for k in counts if k in allowed and counts[k]), key=lambda k: (-counts[k], k))
        return [dict(id=k, **frames[k], self_samples=own[k], inclusive_samples=inclusive[k])
                for k in names[:top]]

    fields = ("schema", "method", "unit", "machine", "build", "attribution", "map_builds", "interval_ms",
              "requested_seconds", "threads", "samples", "image_uuid", "sample_uuid_verified", "run", "allocations")
    result = {k: profile[k] for k in fields if k in profile}
    result["sample_resolution_pct"] = 100 / total
    hottest = sorted(paths, key=lambda p: (-paths[p], p))[:top]
    warnings = list(profile.get("warnings", []))
    if not symbol_only(profile) and sources * 2 < total:
        warnings.append("Fewer than half the samples include mapped QQ source." if sources else
                        "No sampled stack contains a mapped QQ declaration.")
    result.update(_sites(profile, keys, top))
    result.update(matched_samples=matched, shared_samples=folded_samples,
                  self=ranked(own, keys), inclusive=ranked(inclusive, keys),
                  source_samples=sources, source_leaf_samples=leaves, unresolved_samples=unknown,
                  empty_samples=empty, warnings=warnings, paths=[])
    if focus:
        result["descendants"] = ranked(own, frames.keys() - keys)
        result["possible_shared_samples"] = possible
        if not comparison:
            callers = Counter()
            scope = {k for k, name in labels.items() if callers_in in k or callers_in in name} if callers_in else None
            for path, weight in paths.items():
                first = next(i for i, key in enumerate(path) if key in keys)
                if scope is None:
                    caller = path[first - 1] if first else None
                else:
                    caller = next((path[i] for i in range(first - 1, -1, -1) if path[i] in scope), None)
                callers[caller] += weight
            result["unattributed_caller_samples"] = callers.pop(None, 0)
            order = sorted(callers, key=lambda k: (-callers[k], k))
            result["callers"] = [dict(id=k, **frames[k], focus_samples=callers[k]) for k in order[:top]]
            result["callers_in"] = callers_in
            if not matched:
                warnings.append("No definite matches for --focus. Try a broader filter.")
            elif matched < 100 <= total:
                warnings.append(f"Few samples matched --focus ({matched} of {total}). Avoid ranking small differences.")
        if possible:
            warnings.append(f"{possible} additional samples may match shared code. Attribution is ambiguous.")
    for path in hottest:
        names = [labels[k] for k in path]
        if len(names) > 32:
            names = names[:8] + [f"[{len(names)-32} frames omitted]"] + names[-24:]
        result["paths"].append(dict(samples=paths[path], stack=names))
    if folded is not None:
        with folded.open("x", encoding="utf-8") as out:
            for path, n in sorted(paths.items()):
                names = (labels[k].replace(";", ",").replace("\n", " ").replace("\r", " ") for k in path)
                print(";".join(names), n, file=out)
    return result


def child_resources(summary):
    run = summary["run"]
    print(f'Child   elapsed {run["elapsed_ns"]/1e6:.2f} ms   '
          f'CPU {(run["user_ns"]+run["system_ns"])/1e6:.2f} ms   '
          f'peak RSS {run["max_rss_bytes"]/2**20:.2f} MiB   '
          f'build {summary["build"]["artifact_sha256"][:12]}')


def display(summary):
    n = summary["samples"]
    unit = summary["unit"].replace("_", " ")
    thread_noun = "thread" if summary["threads"] == 1 else "threads"
    print(f'{summary["method"]}   {summary["matched_samples"]}/{n} {unit}   '
          f'{summary["threads"]} {thread_noun}   interval {summary["interval_ms"]} ms')
    child_resources(summary)
    print(f'All samples   QQ source {summary["source_samples"]}   QQ leaves {summary["source_leaf_samples"]}   '
          f'unresolved {summary["unresolved_samples"]}   empty {summary["empty_samples"]}')
    for warning in summary["warnings"]:
        print(f"Warning   {warning}")
    for heading in ("self", "inclusive", "descendants"):
        if not summary.get(heading):
            continue
        print(f'\nRanked by {heading:<9}    self    incl     self%   incl%    function (source)')
        for row in summary[heading]:
            a, b = row["self_samples"], row["inclusive_samples"]
            print(f'{"":19}{a:6}  {b:6}   {100*a/n:6.2f}  {100*b/n:6.2f}    {label(row)}')
    if "callers" in summary and summary["matched_samples"]:
        print("\nCallers entering focus   samples")
        for row in summary["callers"]:
            print(f'{row["focus_samples"]:6}   {label(row)}')
        if summary["unattributed_caller_samples"]:
            print(f'{summary["unattributed_caller_samples"]:6}   [no matching caller in captured stack]')
    if summary["sites"] or summary["grouped_samples"]:
        print(f'\nNative leaves   exact PC {summary["located_samples"]}   grouped PCs {summary["grouped_samples"]}')
        for site in summary["sites"]:
            location = f'   {site["file"]}:{site["line"]}' if "file" in site else ""
            print(f'{site["self_samples"]:6}   image +0x{site["image_offset"]:x}   '
                  f'{site["id"]} +{site["symbol_offset"]}   {site["name"]}{location}')
    print("\nHottest paths, caller first")
    for path in summary["paths"]:
        print(f'{path["samples"]:6}   ' + " > ".join(path["stack"]))
