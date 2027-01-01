"""Capture C11 allocation requests and replay C11 or direct counters."""
import heapq
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

if __package__:
    from . import build, report, sampling
else:
    import build
    import report
    import sampling

COUNTERS = build.COUNTERS
FIELDS = (*COUNTERS, "inclusive_requested_bytes")
TIMERS = ("self_ns", "inclusive_ns")
FLAGS = ["-O3", "-std=c11", "-fno-strict-aliasing", "-ffp-contract=off", "-pthread"]
UNIT = "instrumented_ns"
METHOD = "c11.allocations"
LIVE = "c11.live"
SITES = ("live_bytes", "peak_live_bytes")
HEAP = (*SITES, "live_blocks", "peak_live_blocks", "unmatched_releases", "null_results", "tracker_capacity_bytes")
ALLOCATION_METHODS = (METHOD, LIVE, build.DIRECT_ALLOCATIONS)
OUTSIDE = "[outside]"


def instrument(source, mapping, output, scope="", timed=False, live=False):
    """Stream even large compiler translations without retaining the C source."""
    ids = {key: i for i, key in enumerate(mapping, 1)}
    anchor = "#define QQ_PACKED __attribute__"
    inserted = False
    count = 0
    for line in source:
        if line.startswith(anchor):
            if inserted:
                raise ValueError("ambiguous C11 preamble")
            inserted = True
            path = "".join(f"\\{c:03o}" for c in os.fsencode(output.resolve()))
            yield f'#define QP_COUNT {len(mapping)+1}\n#define QP_TIMED {int(timed)}\n#define QP_OUT "{path}"\n'
            yield f"#define QP_LIVE {int(live)}\n"
            header = Path(__file__).with_name("events.h").read_text(encoding="utf-8")
            support = Path(__file__).with_name("live.h").read_text(encoding="utf-8") if live else ""
            yield header.replace('#include "live.h"', support)
        yield line
        if decl := build.DECL.match(line):
            key = decl[1]
            index = ids.pop(key, None)
            if not inserted or index is None:
                raise ValueError("unexpected instrumented function or C11 preamble")
            if not scope or scope == key or scope in report.label(mapping[key]):
                count += 1
                yield f"QpFrame qp_scope __attribute__((cleanup(qp_leave)));qp_enter(&qp_scope,{index});\n"
    if not inserted or ids:
        raise ValueError("instrumented function set differs from map")
    if not count:
        raise ValueError("no functions match the instrumentation scope")


def decode(text, mapping, timed=False, heap=None):
    keys = [OUTSIDE, *mapping]
    fields = FIELDS + TIMERS if timed else FIELDS
    lines = text.splitlines()
    if not lines or lines.pop() != "done":
        raise ValueError("missing or incomplete event data")
    if heap is not None:
        if not lines or not lines[0].startswith("heap "):
            raise ValueError("missing live allocation summary")
        row = lines.pop(0).split()[1:]
        if len(row) != len(HEAP):
            raise ValueError("invalid live allocation summary")
        heap.update(zip(HEAP, map(int, row)))
        fields = (*fields, *SITES)
    records = {}
    for line in lines:
        idx, *values = map(int, line.split())
        if not 0 <= idx < len(keys) or len(values) != len(fields):
            raise ValueError("invalid event record")
        key = keys[idx]
        if key in records:
            raise ValueError("duplicate event record")
        frame = mapping.get(key, dict(name=key, file=None, line=0))
        records[key] = dict(id=key, **frame, **dict(zip(fields, values)))
    counts = totals(records, timed)
    if heap is not None:
        check_heap(heap, records, counts)
    return records


def totals(records, timed=False, direct=False):
    if not isinstance(records, dict) or not records:
        raise ValueError("missing event records")
    fields = COUNTERS if direct else FIELDS + TIMERS if timed else FIELDS
    sums = dict.fromkeys(COUNTERS, 0)
    for key, row in records.items():
        outside = key == OUTSIDE or timed and key == "[outside timed functions]"
        path, line, column = row.get("file"), row.get("line", 0), row.get("column", 0)
        if (row["id"] != key or not isinstance(row["name"], str) or not row["name"]
                or type(line) is not int or not 0 <= line < 2**64 or line and not path
                or type(column) is not int or not 0 <= column < 2**64 or column and not line
                or path is not None and (not isinstance(path, str) or not path)
                or (not outside and not re.fullmatch(r"qqf_[0-9]+", key))
                or (outside and (path or row["name"] != key))):
            raise ValueError("invalid diagnostic function")
        if (any(type(row[k]) is not int or not 0 <= row[k] < 2**64 for k in fields)
                or timed and row["self_ns"] > row["inclusive_ns"]
                or not timed and any(k in row for k in TIMERS)
                or (row["calls"] == 0) != outside
                or direct and "inclusive_requested_bytes" in row
                or not direct and not outside and row["requested_bytes"] > row["inclusive_requested_bytes"]
                or row["requested_bytes"] and not (row["alloc_calls"] or row["realloc_calls"])
                or outside and (row.get("inclusive_requested_bytes") or row.get("inclusive_ns"))):
            raise ValueError("inconsistent diagnostic counters")
        for name in COUNTERS:
            sums[name] += row[name]
    if any(n >= 2**64 for n in sums.values()):
        raise ValueError("diagnostic counter overflow")
    if direct:
        return sums
    # Each invocation can include at most the entire recorded workload.
    elapsed = sum(row["self_ns"] for row in records.values()) if timed else 0
    for row in records.values():
        if (row["inclusive_requested_bytes"] > row["calls"] * sums["requested_bytes"]
                or timed and row["inclusive_ns"] > row["calls"] * elapsed):
            raise ValueError("impossible inclusive totals")
    return sums


def check_heap(heap, records, counts):
    if (not isinstance(heap, dict) or set(heap) != set(HEAP)
            or any(type(n) is not int or not 0 <= n < 2**64 for n in heap.values())):
        raise ValueError("invalid heap summary")
    live = peak = owners = largest = retired = failed = 0
    for row in records.values():
        end, high, n = row.get("live_bytes"), row.get("peak_live_bytes"), row["requested_bytes"]
        if (type(end) is not int or type(high) is not int or not 0 <= end <= high <= n
                or high > heap["peak_live_bytes"]
                or 0 < high < n and row["alloc_calls"] + row["realloc_calls"] == 1):
            raise ValueError("invalid allocation site")
        live += end
        peak += high
        owners += end > 0
        largest = max(largest, high)
        # Each site below its peak retired a block. Each positive request
        # at a zero-peak site needed at least one null result for that site.
        retired += high > end
        failed += n > 0 and not high
    calls = counts["alloc_calls"] + counts["realloc_calls"]
    successes = calls - heap["null_results"]
    blocks = heap["peak_live_blocks"]
    # Even just the 64-bit size in each slot needs 16 bytes per block at half load.
    if (not live == heap["live_bytes"] <= heap["peak_live_bytes"] <= peak
            or heap["peak_live_bytes"] > largest * blocks
            or failed > heap["null_results"] or retired + heap["live_blocks"] > successes
            or not owners <= heap["live_blocks"] <= blocks <= successes
            or heap["tracker_capacity_bytes"] < 16 * blocks
            or bool(blocks) != bool(successes) or bool(blocks) != bool(heap["tracker_capacity_bytes"])
            or heap["peak_live_bytes"] and not blocks):
        raise ValueError("inconsistent live allocation counters")


def _c11_build(data, legacy):
    build.validate_run(data)
    primary = data["build"]
    debug, plain = data["map_builds"]
    build.same_source(primary, debug, plain)
    build.validate_receipt(primary, "instrumented-c11", FLAGS, legacy=legacy)
    if not re.fullmatch("[0-9a-f]{64}", primary["instrumented_c_sha256"]):
        raise ValueError("unexpected diagnostic build")
    for r, lines in ((debug, True), (plain, False)):
        build.validate_receipt(r, "c11", build.flags("c11", lines))
    if legacy:
        data["warnings"].append("Legacy timing capture lacks the Clang identity and byte count.")
    elif not re.fullmatch("[0-9a-f]{64}", primary["clang_sha256"]):
        raise ValueError("invalid diagnostic artifact")


def validate(data):
    """Validate identities and counts without accessing recorded files."""
    timed = data["method"] == "c11.events"
    direct = data["method"] == build.DIRECT_ALLOCATIONS
    sampled = ("samples", "threads", "interval_ms", "requested_seconds", "frames", "stacks", "leaf_sites", "pc_lines")
    if (data["schema"] != report.SCHEMA or not timed and data["method"] not in ALLOCATION_METHODS
            or data["unit"] != (UNIT if timed else "requested_bytes") or any(k in data for k in sampled)):
        raise ValueError("invalid diagnostic format")
    legacy = timed and "schema" not in data["build"] and "allocations" not in data
    if direct:
        build.validate(data)
    else:
        _c11_build(data, legacy)
    counts = totals(data["records"], timed, direct)
    if data["method"] == LIVE:
        check_heap(data.get("heap"), data["records"], counts)
    elif "heap" in data or any(k in row for row in data["records"].values() for k in SITES):
        raise ValueError("unexpected live allocation fields")
    scope = data["instrument"]
    if (not isinstance(scope, str) or direct and scope or
            any(row["calls"] and scope != key and scope not in report.label(row)
                for key, row in data["records"].items())):
        raise ValueError("instrumentation scope disagrees with records")
    if not legacy and (data["allocations"] != counts or any(type(n) is not int for n in data["allocations"].values())):
        raise ValueError("diagnostic totals disagree with records")
    timing_note = "Self and inclusive times include waits and time off CPU."
    if timed and timing_note not in data["warnings"]:
        data["warnings"].append(timing_note)


def capture(args, dest):
    if not hasattr(os, "wait4"):
        raise ValueError("diagnostic captures require POSIX wait4")
    timed = getattr(args, "events", False)
    live = getattr(args, "live", False)
    scope = getattr(args, "instrument", "")
    receipts, mapping = build.map_build(args.qq, args.program, dest)
    data = dest / "events.txt"
    source, binary = dest / "instrumented.c", dest / "instrumented"
    plain = dest / "plain.c"
    if plain.stat().st_size != receipts[1]["artifact_bytes"] or build.digest(plain) != receipts[1]["artifact_sha256"]:
        raise ValueError("C11 source differs from the mapped build")
    with plain.open(encoding="utf-8") as lines, source.open("x", encoding="utf-8") as out:
        out.writelines(instrument(lines, mapping, data, scope, timed, live))
    if build.digest(plain) != receipts[1]["artifact_sha256"]:
        raise ValueError("C11 source changed during instrumentation")
    clang = shutil.which("clang")
    if not clang:
        raise ValueError("diagnostic capture requires Clang")
    cc, generated = build.digest(Path(clang)), build.digest(source)
    subprocess.run([clang, *FLAGS, source, "-lm", "-o", binary], check=True)
    if build.digest(source) != generated or build.digest(Path(clang)) != cc:
        raise ValueError("compiler or diagnostic source changed during compilation")
    artifact = build.digest(binary)
    run = sampling.run_child([binary, *args.argv], dest / "stdout")
    run.pop("pid")
    if artifact != build.digest(binary) or build.digest(source) != generated:
        raise ValueError("diagnostic binary or source changed during capture")
    extra = {"heap": {}} if live else {}
    records = decode(data.read_text(encoding="ascii"), mapping, timed, extra.get("heap"))
    warnings = ["Separate diagnostic build. Counters can contend and cleanup can increase stack use.",
                "Inclusive totals count nested calls including recursion."]
    if live:
        warnings.append("Tracks requests in generated C by latest successful allocation site. Peaks follow tracker lock order across threads.")
        warnings.append("Excludes library internals, allocator slack and tracker storage. Unobserved releases can leave entries at exit.")
        if extra["heap"]["unmatched_releases"]:
            warnings.append("Some released pointers had no tracked allocation.")
    else:
        warnings.insert(1, "Generated C malloc/calloc/realloc requests exclude allocator overhead and live memory.")
    if platform.system() == "Linux":
        warnings.append(sampling.LINUX_RSS)
    if scope:
        warnings.append("Work in uninstrumented calls belongs to the nearest instrumented caller.")
    metadata = dict(compiler=receipts[1]["compiler"], compiler_sha256=receipts[1]["compiler_sha256"],
                    target="instrumented-c11", flags=FLAGS, artifact_sha256=artifact, clang_sha256=cc,
                    schema=1, release=True, artifact_bytes=binary.stat().st_size,
                    source_sha256=receipts[1]["source_sha256"], instrumented_c_sha256=generated)
    return dict(schema=report.SCHEMA, build=metadata, machine=platform.machine(), map_builds=receipts,
                method="c11.events" if timed else LIVE if live else METHOD, unit=UNIT if timed else "requested_bytes",
                run=run, warnings=warnings, records=records, allocations=totals(records, timed), instrument=scope, **extra)


def headings(method):
    if method == LIVE:
        return ("peak_live_bytes", "live_bytes", "requested_bytes")
    if method == "c11.events":
        return ("self_ns", "calls", "requested_bytes", "inclusive_ns", "inclusive_requested_bytes")
    if method == build.DIRECT_ALLOCATIONS:
        return ("requested_bytes", "alloc_calls", "realloc_calls", "calls")
    return ("requested_bytes", "alloc_calls", "realloc_calls", "inclusive_requested_bytes", "calls")


def rank(data, top, focus):
    if data["schema"] != report.SCHEMA or data["unit"] not in (UNIT, "requested_bytes"):
        raise ValueError("unrecognized diagnostic format")
    summary = {k: v for k, v in data.items() if k not in ("records", *TIMERS, "inclusive_requested_bytes")}
    selected = [r for key, r in data["records"].items() if focus in key or focus in report.label(r)]
    summary["totals"] = {name: sum(r[name] for r in selected) for name in COUNTERS}
    summary["matched_functions"] = sum(r["calls"] > 0 for r in selected)
    for name in headings(data["method"]):
        rows = (r for r in selected if r[name])
        summary[name] = heapq.nsmallest(top, rows, key=lambda r: (-r[name], r["id"]))
    return summary


def display(summary):
    counts = summary["totals"]
    timed = summary["unit"] == UNIT
    inclusive = summary["method"] != build.DIRECT_ALLOCATIONS
    print(f'{summary["method"]}   {summary["matched_functions"]} matched functions   '
          f'{counts["calls"]:,} calls   {counts["alloc_calls"]:,} alloc   {counts["realloc_calls"]:,} realloc   '
          f'{counts["requested_bytes"]:,} requested bytes')
    report.child_resources(summary)
    for warning in summary["warnings"]:
        print(f"Warning   {warning}")
    live = "heap" in summary
    if live:
        h = summary["heap"]
        print(f'Tracked requests   {h["peak_live_bytes"]:,} peak bytes   {h["live_bytes"]:,} bytes at exit   '
              f'{h["live_blocks"]:,} blocks at exit   {h["unmatched_releases"]:,} unmatched releases')
    for heading in headings(summary["method"]):
        if not summary[heading]:
            continue
        print(f"\nRanked by {heading}")
        columns = "   self ms    incl ms " if timed else ""
        if live:
            columns = "   peak bytes    exit bytes "
        extra = "      incl bytes" if inclusive else ""
        print(f"       calls {columns}      alloc   realloc      self bytes{extra}   function")
        for r in summary[heading]:
            durations = f'{r["self_ns"]/1e6:10.3f} {r["inclusive_ns"]/1e6:10.3f} ' if timed else ""
            if live:
                durations = f'{r["peak_live_bytes"]:13,} {r["live_bytes"]:13,} '
            extra = f' {r["inclusive_requested_bytes"]:15,}' if inclusive else ""
            print(f'{r["calls"]:12,} {durations}{r["alloc_calls"]:11,} {r["realloc_calls"]:9,} '
                  f'{r["requested_bytes"]:15,}{extra}   {report.label(r)}')
