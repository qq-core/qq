#!/usr/bin/env python3
"""Build, check and time the parallel Linux source search pilot."""
import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from build import HERE, ROOT, SOURCES, build, build_qq, digest, install_rg, snapshot
from apps.flagship import mount_identity, order, parse_build_json, verify_prepared_qq
from apps.runtime import capture_runtime, validate_runtime
import checks
import fixtures
import isolation

TIERS = {"byte": checks.BYTE, "repo": checks.REPO}
CACHES = ("warm", "cold")
# Seven rotations and their reversals also balance the two repository programs.
BLOCK = 2 * len(checks.BYTE)


def tiers(info):
    if type(info.get("vs_rg")) is not bool:
        raise ValueError("Missing comparison mode. Run prepare again.")
    return dict.fromkeys(TIERS, checks.REPO) if info["vs_rg"] else TIERS


def executables(work, info):
    return {name: work / "bin" / name for name in info}


def prepare(args):
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        raise ValueError("Use an empty work directory")
    info = build(work, args.qq.resolve(), args.pcre2_header, args.vs_rg)
    info["checks"] = checks.check(work / "controls", executables(work, info["programs"]))
    print("Projecting Linux 6.12 and computing the independent Python results", flush=True)
    fixtures.extract(work, args.archive)
    info["corpus"] = fixtures.reference(work)
    info["coverage"] = checks.check_coverage(work, executables(work, info["programs"]), tiers(info))
    write_rows(work / "prepared.json", [info], indent=2)
    for mode, stats in info["corpus"]["tiers"].items():
        print(f"{mode} searches {stats['files']:,} files and {stats['bytes']:,} bytes")


def read_prepared(path):
    data = path.read_bytes()
    return parse_build_json(data), sha256(data).hexdigest()


def verify(work, info, *, check_link_inputs=True):
    selected = tiers(info)
    if set(info["programs"]) != set(selected["byte"]):
        raise ValueError("Incomplete program set")
    cache_pages = info["corpus"].get("cache_pages")
    if (not isinstance(cache_pages, dict)
            or any(type(cache_pages.get(k)) is not int or cache_pages[k] <= 0 for k in ("page_size", *TIERS))):
        raise ValueError("Missing or invalid cache page counts. Run prepare again.")
    verify_prepared_qq(work, info, HERE / SOURCES["qq"][0])
    if snapshot(info["vs_rg"]) != info["sources"] or digest(work / "sample") != info["launcher_sha256"]:
        raise ValueError("Source or timing launcher changed")
    if (check_link_inputs and not info["vs_rg"]
            and digest(Path(info["pcre2"]["path"])) != info["pcre2"]["sha256"]):
        raise ValueError("PCRE2 library changed")
    for name, exe in executables(work, info["programs"]).items():
        if digest(exe) != info["programs"][name]["sha256"]:
            raise ValueError(f"Executable changed for {name}")
    tree_sha256, observed_pages = fixtures.scan_projection(work / "linux", cache_pages["page_size"])
    if tree_sha256 != info["corpus"]["tree_sha256"]:
        raise ValueError("The prepared corpus changed")
    if observed_pages != cache_pages:
        raise ValueError("The prepared cache page counts disagree with the corpus")
    if info["corpus"]["queries"] != {k: list(v) for k, v in fixtures.QUERIES.items()}:
        raise ValueError("Search queries changed")
    for mode, programs in selected.items():
        data = info["corpus"]["tiers"][mode]
        coverage = info.get("coverage", {}).get(mode, {})
        workers = coverage.get("workers")
        if (set(data["results"]) != set(fixtures.REFERENCE_CASES)
                or coverage.get("programs") != list(programs)
                or type(workers) is not int or not 1 <= workers <= 4):
            raise ValueError(f"Incomplete full-tree coverage check for {mode}")
        for k, result in data["results"].items():
            if digest(work / f"{mode}-{k}.out") != result["sha256"]:
                raise ValueError(f"Reference changed for {mode} {k}")


def host(cpus, work):
    cpuinfo = Path("/proc/cpuinfo").read_text().splitlines()
    model = next(s.split(":", 1)[1].strip() for s in cpuinfo if s.startswith("model name"))
    topology = [Path(f"/sys/devices/system/cpu/cpu{i}/topology/thread_siblings_list") for i in cpus]
    siblings = [path.read_text().strip() if path.is_file() else None for path in topology]
    policy = [Path(f"/sys/devices/system/cpu/cpu{i}/cpufreq/scaling_governor") for i in cpus]
    governor = [path.read_text().strip() if path.is_file() else None for path in policy]
    corpus = work / "linux"
    volume = subprocess.check_output(["findmnt", "-n", "-o", "SOURCE,FSTYPE", "-T", corpus], text=True)
    return dict(cpus=cpus, model=model, governor=governor, volume=volume.strip(), corpus_mount=mount_identity(corpus),
                kernel=platform.release(), machine=platform.machine(), siblings=siblings,
                pagesize=os.sysconf("SC_PAGE_SIZE"), clock_ticks=os.sysconf("SC_CLK_TCK"))


def check_runtime(runtime, info):
    libraries = validate_runtime(runtime, ("sample", *info["programs"]))
    if not info["vs_rg"]:
        for name in ("c", "zig"):
            if not any(lib["name"] == "libpcre2-8.so.0" for lib in libraries[name]):
                raise ValueError(f"Missing runtime PCRE2 library for {name}")


def runtime_identity(work, info):
    programs = {"sample": work / "sample", **executables(work, info["programs"])}
    variables = ("RUST_MIN_STACK",)
    if "go" in programs:
        variables += ("GODEBUG", "GOGC", "GOMEMLIMIT")
    runtime = capture_runtime(programs, cwd=work / "linux", extra_variables=variables)
    check_runtime(runtime, info)
    return runtime


def sample(work, name, mode, query, cache, cpus, expected, file_count, cache_pages, *, siblings):
    exe = work / "bin" / name
    command = checks.command(exe, name, len(cpus), mode, fixtures.QUERIES[query])
    counter_args = ["--siblings", *map(str, siblings), "--"] if siblings else []
    args = ["taskset", "-c", ",".join(map(str, cpus)), work / "sample", cache, *counter_args, *command]
    p = subprocess.run(args, cwd=work / "linux", capture_output=True, timeout=240)
    if p.returncode:
        raise ValueError(f"{name} exit {p.returncode} in {cache} {mode}/{query}, {p.stderr[:240]!r}")
    checks.compare(p.stdout, expected, f"{cache} {mode}/{query} {name}")
    metrics, *counters = p.stderr.splitlines()
    ns, kib, switches, blocks, files, pages, resident = map(int, metrics.split())
    if files != file_count:
        raise ValueError("Unexpected corpus size")
    data = dict(name=name, ns=ns, peak_kib=kib or None, involuntary_switches=switches,
                input_blocks=blocks, resident=resident, pages=pages)
    if siblings:
        if not counters:
            raise ValueError("The timing launcher did not report sibling counter availability")
        data["sibling_counters"] = isolation.decode(counters, siblings)
        if data["sibling_counters"] is not None:
            isolation.deltas(data["sibling_counters"], siblings, ns)
    elif counters:
        raise ValueError("Unexpected timing launcher output")
    validate_sample(data, mode, cache, cache_pages)
    return data


def validate_sample(data, mode, cache, cache_pages):
    if not isinstance(data, dict) or "peak_kib" not in data:
        raise ValueError("Missing timing, memory or page counts")
    if "vmhwm_kib" in data:
        raise ValueError("Timed samples cannot contain isolated VmHWM readings")
    resident, pages = data.get("resident"), data.get("pages")
    metrics = ("ns", "pages", "resident", "involuntary_switches", "input_blocks")
    peak = data["peak_kib"]
    if (any(not isolation.is_u64(data.get(k)) for k in metrics)
            or data["ns"] == 0 or pages == 0 or resident > pages
            or peak is not None and (not isolation.is_u64(peak) or peak == 0)):
        raise ValueError("Invalid timing, memory or page counts")
    if pages != cache_pages["byte"]:
        raise ValueError(f"Unexpected full-tree page count, got {pages}, expected {cache_pages['byte']}")
    # The launcher reports aggregate observations. In the worst case all
    # resident cold pages or missing warm pages belong to the selected tier.
    outside_target = resident if cache == "cold" else pages - resident
    limit = cache_pages[mode] // 100
    if outside_target > limit:
        raise ValueError(f"Failed to establish {cache} page-cache state for {mode}: "
                         f"{outside_target} pages outside target in the full tree, limit {limit}")


def checkpoint(pause):
    if pause is None:
        return
    try:
        pause.lstat()
    except FileNotFoundError:
        return
    except OSError as error:
        print(f"qq-rg could not check pause marker {pause}: {error}", file=sys.stderr)
    else:
        print(f"qq-rg measurement paused by {pause}", file=sys.stderr)
    raise SystemExit(os.EX_TEMPFAIL)


def record(work, info, cohort, mode, query, cache, rounds, batch, *, check_batch):
    check_batch()
    programs = tiers(info)[mode]
    expected = (work / f"{mode}-{query}.out").read_bytes()
    files = info["corpus"]["tiers"]["byte"]["files"] + len(fixtures.RULES)
    cache_pages = info["corpus"]["cache_pages"]
    dest = work / "runs" / f"{mode}-{query}-{cache}.jsonl"
    done = read_rounds(dest, cohort, programs, cache_pages)
    stop = min(rounds, len(done) + batch)
    pending = []
    siblings = isolation.siblings(cohort["host"])
    for i in range(len(done), stop):
        names = order(programs, i)
        stamp = datetime.now(timezone.utc).isoformat()
        data = []
        for name in names:
            check_batch()
            data.append(sample(work, name, mode, query, cache, cohort["host"]["cpus"], expected, files, cache_pages,
                               siblings=siblings))
        row = dict(cohort=cohort, index=i, start=stamp, mode=mode, query=query, cache=cache, samples=data)
        if i == 0:
            # Fresh processes after the first round. The cache state applies to the timed samples only.
            memory = {}
            for name in names:
                check_batch()
                memory[name] = checks.check_search(work / "linux", work / "bin" / name, name, mode, query,
                                                   fixtures.QUERIES[query], expected, len(cohort["host"]["cpus"]),
                                                   timeout=240, memory=True)
            row["vmhwm_kib"] = memory
        pending.append(row)
        print(f"{mode} {query} {cache} {i + 1}/{rounds}", flush=True)
    if pending:
        isolation.validate_windows(done + pending, siblings)
    return dest, done, pending


def read_rounds(path, cohort, programs, cache_pages):
    rows = []
    if path.exists():
        siblings = isolation.siblings(cohort["host"])
        with path.open("rb") as saved:
            for index, line in enumerate(saved):
                row = read_round(line, path, index, cohort, programs)
                for entry in row["samples"]:
                    validate_sample(entry, row["mode"], row["cache"], cache_pages)
                rows.append(row)
        isolation.validate_windows(rows, siblings)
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
            or type(row.get("index")) is not int or row["index"] != index or row.get("cohort") != cohort
            or not isinstance(samples, list) or len(samples) != len(programs)
            or any(not isinstance(entry, dict) for entry in samples)
            or [s.get("name") for s in samples] != order(programs, index)):
        raise ValueError(problem)
    limit = cohort["rounds"][mode]
    if index >= limit:
        raise ValueError(f"Too many saved rounds in {path}. Expected at most {limit}.")
    if index == 0:
        memory = row.get("vmhwm_kib")
        if (not isinstance(memory, dict) or memory.keys() != set(programs)
                or any(n is not None and (not isolation.is_u64(n) or n == 0) for n in memory.values())):
            raise ValueError(f"Invalid isolated VmHWM readings at {path}")
    elif "vmhwm_kib" in row:
        raise ValueError(f"Unexpected isolated VmHWM readings at {path} round {index}")
    return row


def cases(args):
    for mode in [args.tier] if args.tier else TIERS:
        for query in [args.query] if args.query else fixtures.QUERIES:
            for cache in [args.cache] if args.cache else CACHES:
                yield mode, query, cache


def read_coverage(work, info, cohort):
    path = work / "runs" / "coverage.json"
    if not path.is_file():
        return {}
    evidence = parse_build_json(path.read_bytes())
    coverage = evidence.get("tiers") if isinstance(evidence, dict) else None
    if not isinstance(coverage, dict) or evidence.get("cohort") != cohort:
        raise ValueError("Full-tree coverage belongs to a different measurement cohort")
    programs = tiers(info)
    workers = len(cohort["host"]["cpus"])
    for mode, result in coverage.items():
        if (mode not in programs or not isinstance(result, dict) or result.get("programs") != list(programs[mode])
                or type(result.get("workers")) is not int or result["workers"] != workers):
            raise ValueError(f"Invalid measured coverage for {mode}")
    return coverage


def write_rows(dest, rows, *, indent=None):
    out = tempfile.NamedTemporaryFile("w", dir=dest.parent, delete=False)
    temp = Path(out.name)
    try:
        with out:
            out.writelines(json.dumps(row, indent=indent) + "\n" for row in rows)
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)


def ensure_coverage(work, info, cohort, selected, *, check_batch=None):
    coverage = read_coverage(work, info, cohort)
    missing = {mode: names for mode, names in tiers(info).items() if mode in selected and mode not in coverage}
    if missing:
        workers = len(cohort["host"]["cpus"])
        coverage.update(checks.check_coverage(work, executables(work, info["programs"]), missing,
                                              workers=workers, before_search=check_batch))
        if check_batch is not None:
            check_batch()
        write_rows(work / "runs" / "coverage.json", [dict(cohort=cohort, tiers=coverage)])


def measure(args):
    pause = getattr(args, "pause_file", None)
    checkpoint(pause)
    work = args.work.resolve()
    cpus = list(map(int, args.cpus.split(",")))
    if not isolation.valid_measured_cpus(cpus) or not set(cpus) <= os.sched_getaffinity(0):
        raise ValueError(f"Choose 1 to {isolation.MAX_MEASURED_CPUS} distinct CPUs in the process affinity mask")
    # Keep the output reader in the same CPU budget as the timed process.
    os.sched_setaffinity(0, cpus)

    def check_batch():
        checkpoint(pause)
        if os.sched_getaffinity(0) != set(cpus):
            raise ValueError("Driver CPU affinity changed during measurement")

    check_batch()
    if args.blocks < 1 or args.batch <= 0:
        raise ValueError("Use positive block and batch counts")
    prepared = work / "prepared.json"
    info, prepared_sha256 = read_prepared(prepared)
    rounds = dict.fromkeys(TIERS, args.blocks * BLOCK)
    cohort = dict(host=host(cpus, work), prepared_sha256=prepared_sha256, rounds=rounds)
    verify(work, info)
    cache_pages = info["corpus"]["cache_pages"]
    if cohort["host"]["pagesize"] != cache_pages["page_size"]:
        raise ValueError("Host page size differs from prepare. Run prepare again.")
    cohort["runtime"] = runtime_identity(work, info)
    os.environ.update(GOMAXPROCS=str(len(cpus)), BLOOD_THREADS=str(len(cpus)))
    (work / "runs").mkdir(exist_ok=True)
    for path in (work / "runs").glob("*.jsonl"):
        read_rounds(path, cohort, tiers(info)[path.name.split("-", 1)[0]], cache_pages)
    selected = list(cases(args))
    check_batch()
    ensure_coverage(work, info, cohort, {mode for mode, _, _ in selected}, check_batch=check_batch)
    records = [record(work, info, cohort, mode, query, cache, rounds[mode], args.batch, check_batch=check_batch)
               for mode, query, cache in selected]
    check_batch()
    verify(work, info)
    if digest(prepared) != cohort["prepared_sha256"]:
        raise ValueError("Prepared manifest changed during measurement")
    if runtime_identity(work, info) != cohort["runtime"]:
        raise ValueError("Runtime libraries or loader settings changed during measurement")
    if host(cpus, work) != cohort["host"]:
        raise ValueError("Recorded host settings changed during measurement")
    check_batch()
    for dest, done, pending in records:
        if not pending:
            continue
        write_rows(dest, done + pending)


def report(args, *, require_isolation=False):
    work = args.work.resolve()
    prepared = work / "prepared.json"
    info, prepared_sha256 = read_prepared(prepared)
    verify(work, info, check_link_inputs=False)
    cache_pages = info["corpus"]["cache_pages"]
    selected = list(cases(args))
    first = work / "runs" / ("-".join(selected[0]) + ".jsonl")
    if not first.is_file() or first.stat().st_size == 0:
        raise ValueError(f"No measurements for {first.stem}")
    with first.open("rb") as saved:
        first_row = parse_build_json(saved.readline())
    cohort = first_row.get("cohort") if isinstance(first_row, dict) else None
    host = cohort.get("host") if isinstance(cohort, dict) else None
    round_counts = cohort.get("rounds") if isinstance(cohort, dict) else None
    rounds = round_counts.get("byte") if isinstance(round_counts, dict) else None
    if (not isinstance(host, dict) or not isolation.valid_measured_cpus(host.get("cpus"))
            or host.get("pagesize") != cache_pages["page_size"] or cohort.get("prepared_sha256") != prepared_sha256
            or type(rounds) is not int or rounds < BLOCK or rounds % BLOCK
            or round_counts != dict.fromkeys(TIERS, rounds)):
        raise ValueError("Incompatible measurements")
    check_runtime(cohort.get("runtime"), info)
    coverage = read_coverage(work, info, cohort)
    selected_tiers = dict.fromkeys(mode for mode, _, _ in selected)
    missing = [mode for mode in selected_tiers if mode not in coverage]
    if missing:
        raise ValueError(f"Missing measured full-tree coverage for {', '.join(missing)}. Run measure for those tiers.")
    results = []
    lines = []
    cpu_isolation = {}
    for mode, k, cache in selected:
        programs = tiers(info)[mode]
        path = work / f"runs/{mode}-{k}-{cache}.jsonl"
        rows = read_rounds(path, cohort, programs, cache_pages)
        if len(rows) != cohort["rounds"][mode]:
            raise ValueError(f"Expected {cohort['rounds'][mode]} complete rounds in {path}")
        cpu_isolation[path.stem] = isolation.assess(rows, cohort["host"])
        for name in programs:
            data = [s for r in rows for s in r["samples"] if s["name"] == name]
            times = [s["ns"] / 1e6 for s in data]
            q1, median, q3 = statistics.quantiles(times, n=4, method="inclusive")
            rss = [s["peak_kib"] for s in data if s["peak_kib"]]
            peak = max(rss, default=None)
            vmhwm = rows[0]["vmhwm_kib"][name]
            fractions = [s["resident"] / s["pages"] for s in data]
            results.append(dict(tier=mode, query=k, cache=cache, name=name,
                                median_ms=median, iqr_ms=q3 - q1, peak_kib=peak, rss_samples=len(rss),
                                vmhwm_kib=vmhwm, min_resident=min(fractions), max_resident=max(fractions)))
            lines.append(f"{mode:4} {k:7} {cache} {name:10} {median:9.2f} ms  "
                         f"IQR {q3-q1:7.2f}  wait4 {peak} KiB ({len(rss)}/{len(data)})  "
                         f"separate VmHWM {vmhwm} KiB")
    failed = [label for label, decision in cpu_isolation.items() if decision["status"] != "qualified"]
    if require_isolation and failed:
        raise ValueError(f"Sibling CPU counter checks failed for {', '.join(failed)}")
    labels = ["-".join(case) for case in selected]
    comparisons = {mode: "ripgrep" if names == checks.REPO else "local-references"
                   for mode, names in tiers(info).items() if mode in selected_tiers}
    out = dict(cohort=cohort, cases=labels, comparisons=comparisons, results=results, cache_pages=cache_pages,
               cpu_isolation=cpu_isolation, sibling_counter_note=isolation.COUNTER_NOTE,
               full_tree_coverage={mode: coverage[mode] for mode in selected_tiers},
               residency="Fractions cover the full tree. Each tier sets its own cache limit.",
               vmhwm="One untimed run per case without cache control")
    suffix = ""
    if args.tier or args.query or args.cache:
        suffix = f"-{args.tier or 'all'}-{args.query or 'all'}-{args.cache or 'all'}"
        print(f"Selected cases only ({rounds} rounds each): {', '.join(labels)}")
    write_rows(work / f"summary{suffix}.json", [out], indent=2)
    for label, decision in cpu_isolation.items():
        if decision["status"] == "diagnostic":
            print(f"{label}  Diagnostic timing. {decision['reason']}.")
        else:
            print(f"{label}  Passed the sibling CPU counter checks.")
    if "local-references" in comparisons.values():
        print("The byte tier is diagnostic. The local implementations use different regex prefilters.")
    print("\n".join(lines))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    for action in ("check", "prepare", "measure", "report"):
        p = subs.add_parser(action)
        if action != "check":
            p.add_argument("work", type=Path)
        if action in ("check", "prepare"):
            p.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
        if action == "check":
            p.add_argument("--vs-rg", action="store_true", help="Also check the installed ripgrep")
            p.add_argument("--safety-cfg-cutover", action="store_true", help="Also check with the new safety analysis")
        if action == "prepare":
            p.description = "Prepare qq and installed ripgrep for both search tiers."
            mode = p.add_mutually_exclusive_group()
            mode.add_argument("--local-references", dest="vs_rg", action="store_false",
                              help="Include local implementations for diagnostic timing")
            mode.add_argument("--vs-rg", action="store_true", help=argparse.SUPPRESS)
            p.set_defaults(vs_rg=True)
            p.add_argument("--archive", type=Path)
            p.add_argument("--pcre2-header", type=Path, default=Path("/usr/include/pcre2.h"),
                           help="PCRE2 include path for --local-references")
        if action in ("measure", "report"):
            p.add_argument("--tier", choices=TIERS)
            p.add_argument("--query", choices=fixtures.QUERIES)
            p.add_argument("--cache", choices=CACHES)
        if action == "measure":
            p.add_argument("--cpus", required=True, help="Comma-separated Linux CPU numbers")
            p.add_argument("--blocks", type=int, default=1, help=f"{BLOCK} rounds per tier in each block")
            p.add_argument("--batch", type=int, default=1000, help="Maximum new rounds per selected case")
            p.add_argument("--pause-file", type=Path,
                           help="exit 75 between verified jobs and keep previously saved rounds")
        if action == "report":
            p.add_argument("--require-isolation", action="store_true",
                           help="Write a summary only if every selected case passes the sibling CPU counter checks")
    args = parser.parse_args()
    if args.action == "check":
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            programs, _, _ = build_qq(work, args.qq.resolve(), HERE / "search.qq", cutover=args.safety_cfg_cutover)
            if args.vs_rg:
                install_rg(work, programs)
            checks.check(work / "controls", executables(work, programs))
    elif args.action == "report":
        report(args, require_isolation=args.require_isolation)
    else:
        {"prepare": prepare, "measure": measure}[args.action](args)


if __name__ == "__main__":
    main()
