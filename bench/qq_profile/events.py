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
ALLOCATION_METHODS = (METHOD, build.DIRECT_ALLOCATIONS)
OUTSIDE = "[outside]"


def instrument(source, mapping, output, scope="", timed=False):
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
            yield Path(__file__).with_name("events.h").read_text(encoding="utf-8")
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


def decode(text, mapping, timed=False):
    keys = [OUTSIDE, *mapping]
    fields = FIELDS + TIMERS if timed else FIELDS
    lines = text.splitlines()
    if not lines or lines.pop() != "done":
        raise ValueError("missing or incomplete event data")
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
    totals(records, timed)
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


def _c11_build(data, legacy):
    build.validate_run(data)
    primary = data["build"]
    debug, plain = data["map_builds"]
    build.same_source(primary, debug, plain)
    if (primary["target"] != "instrumented-c11" or primary["flags"] != FLAGS
            or not re.fullmatch("[0-9a-f]{64}", primary["instrumented_c_sha256"])):
        raise ValueError("unexpected diagnostic build")
    for r in (primary, debug, plain):
        for field in ("artifact_sha256", "compiler_sha256", "source_sha256"):
            if not re.fullmatch("[0-9a-f]{64}", r[field]):
                raise ValueError(f"invalid {field} in capture")
    for r, suffix in ((debug, ["-g"]), (plain, [])):
        if (type(r["schema"]) is not int or r["schema"] != 1 or r["target"] != "c11" or r["release"] is not True
                or type(r["artifact_bytes"]) is not int or r["artifact_bytes"] <= 0
                or r["flags"] != ["-t", "c11", "--release", "-O3", *suffix]):
            raise ValueError("unexpected diagnostic map build")
    if legacy:
        data["warnings"].append("Legacy timing capture lacks the Clang identity and byte count.")
    elif (type(primary["schema"]) is not int or primary["schema"] != 1 or primary["release"] is not True
          or type(primary["artifact_bytes"]) is not int or primary["artifact_bytes"] <= 0
          or not re.fullmatch("[0-9a-f]{64}", primary["clang_sha256"])):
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
    scope = data["instrument"]
    if (not isinstance(scope, str) or direct and scope or
            any(row["calls"] and scope != key and scope not in report.label(row)
                for key, row in data["records"].items())):
        raise ValueError("instrumentation scope disagrees with records")
    if not legacy and (data["allocations"] != counts or any(type(n) is not int for n in data["allocations"].values())):
        raise ValueError("diagnostic totals disagree with records")


def capture(args, dest):
    if not hasattr(os, "wait4"):
        raise ValueError("diagnostic captures require POSIX wait4")
    timed = getattr(args, "events", False)
    scope = getattr(args, "instrument", "")
    receipts, mapping = build.map_build(args.qq, args.program, dest)
    data = dest / "events.txt"
    source, binary = dest / "instrumented.c", dest / "instrumented"
    plain = dest / "plain.c"
    if plain.stat().st_size != receipts[1]["artifact_bytes"] or build.digest(plain) != receipts[1]["artifact_sha256"]:
        raise ValueError("C11 source differs from the mapped build")
    with plain.open(encoding="utf-8") as lines, source.open("x", encoding="utf-8") as out:
        out.writelines(instrument(lines, mapping, data, scope, timed))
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
    records = decode(data.read_text(encoding="ascii"), mapping, timed)
    warnings = ["Separate diagnostic build. Counters can contend and cleanup can increase stack use.",
                "Generated C malloc/calloc/realloc requests exclude allocator overhead and live memory.",
                "Inclusive totals count nested calls including recursion."]
    if scope:
        warnings.append("Work in uninstrumented calls belongs to the nearest instrumented caller.")
    metadata = dict(compiler=receipts[1]["compiler"], compiler_sha256=receipts[1]["compiler_sha256"],
                    target="instrumented-c11", flags=FLAGS, artifact_sha256=artifact, clang_sha256=cc,
                    schema=1, release=True, artifact_bytes=binary.stat().st_size,
                    source_sha256=receipts[1]["source_sha256"], instrumented_c_sha256=generated)
    return dict(schema=report.SCHEMA, build=metadata, machine=platform.machine(), map_builds=receipts,
                method="c11.events" if timed else METHOD, unit=UNIT if timed else "requested_bytes",
                run=run, warnings=warnings, records=records, allocations=totals(records, timed), instrument=scope)


def headings(method):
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
    for warning in summary["warnings"]:
        print(f"Warning   {warning}")
    for heading in headings(summary["method"]):
        if not summary[heading]:
            continue
        print(f"\nRanked by {heading}")
        columns = "   self ms    incl ms " if timed else ""
        extra = "      incl bytes" if inclusive else ""
        print(f"       calls {columns}      alloc   realloc      self bytes{extra}   function")
        for r in summary[heading]:
            durations = f'{r["self_ns"]/1e6:10.3f} {r["inclusive_ns"]/1e6:10.3f} ' if timed else ""
            extra = f' {r["inclusive_requested_bytes"]:15,}' if inclusive else ""
            print(f'{r["calls"]:12,} {durations}{r["alloc_calls"]:11,} {r["realloc_calls"]:9,} '
                  f'{r["requested_bytes"]:15,}{extra}   {report.label(r)}')
