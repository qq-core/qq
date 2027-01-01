#!/usr/bin/env python3
"""Check qq-data, prepare six clean builds, then measure byte-checked, interleaved runs."""
import argparse
import json
import os
import platform
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

import fixtures
from build import HERE, PROGRAMS, ROOT, SOURCES, build, digest, qq_build, snapshot
from apps import runtime
from apps.flagship import parse_build_json, valid_rss, verify_prepared_qq, vmhwm
from apps.interleave import even_blocks
from apps.rg import isolation

MIN_BYTES = 500 * 1024**2
MAX_RSS_KIB = 64 * 1024
BLOCK = 2 * len(PROGRAMS)
LABELS = {"qq": "qq", "c": "C17", "rust": "Rust", "go": "Go", "zig": "Zig", "blood": "Blood"}
RUNTIME_VARIABLES = ("GODEBUG", "GOGC", "GOMAXPROCS", "GOMEMLIMIT", "LANG", "LC_ALL", "LC_CTYPE", "LOCPATH")


def command(work, program, folder):
    return [work / "bin" / program, "keyed", *(folder / name for name in fixtures.INPUTS)]


def check(work, programs):
    root = work / "controls"
    cases = list(fixtures.controls(root))
    smoke, invalid = fixtures.cli_controls(root)
    for name in programs:
        for folder, expected in cases:
            cmd = command(work, name, folder)
            result = subprocess.run(cmd, capture_output=True, timeout=15)
            if expected is None:
                ok = result.returncode > 0 and not result.stdout
            else:
                ok = result.returncode == 0 and result.stdout == expected
            if not ok:
                raise ValueError(f"{name} failed {folder.name}: exit {result.returncode}, "
                                 f"stdout {result.stdout[:160]!r}, stderr {result.stderr[:160]!r}")
        binary = (work / "bin" / name).absolute()
        for label, _, args in invalid:
            result = subprocess.run([binary, *args], cwd=smoke, capture_output=True, timeout=15)
            if result.returncode <= 0 or result.stdout:
                raise ValueError(f"{name} failed to reject {label}: {args}")
    labels = [folder.name for folder, _ in cases] + [label for label, _, _ in invalid]
    print(f"{len(labels)} controls passed for each of {', '.join(programs)}", flush=True)
    return labels


def inputs(work):
    return {name: dict(bytes=(work / name).stat().st_size, sha256=digest(work / name))
            for name in (*fixtures.INPUTS, "expected.out")}


def runtime_identity(work):
    programs = {"sample": work / "sample", **{name: work / "bin" / name for name in PROGRAMS}}
    # Preparation and measurement can run with different scheduling priorities.
    return runtime.capture_runtime(programs, extra_variables=RUNTIME_VARIABLES, include_scheduler=False)


def prepare(args, qq):
    work = args.directory.resolve()
    if not 1 <= args.rows <= 10_000_000 or not 1 <= args.services <= 65_536:
        raise ValueError("Expected 1..10000000 rows and 1..65536 services")
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        raise ValueError("Prepare requires an empty directory")
    info = build(work, qq, args.cdeps)
    info["runtime"] = runtime_identity(work)
    info["controls"] = check(work, PROGRAMS)
    print(f"Generating and independently reading {args.rows:,} rows", flush=True)
    expected = fixtures.generate(work, args.rows, args.services, args.seed)
    (work / "expected.out").write_bytes(expected)
    data = json.loads(expected.split(b"\n", 1)[0])
    if data["rows"] != args.rows:
        raise ValueError("Unexpected row count")
    info["workload"] = dict(rows=args.rows, seed=args.seed, service_pool=args.services,
                            groups=len(data["services"]), invalid=data["invalid"], selected=data["selected"])
    info["inputs"] = inputs(work)
    info["stream_bytes"] = sum(info["inputs"][file]["bytes"] for file in fixtures.INPUTS[1:])
    (work / "prepared.json").write_text(json.dumps(info, indent=2) + "\n")
    print(f"{info['stream_bytes']:,} stream bytes, expected SHA-256 {info['inputs']['expected.out']['sha256']}")


def check_output(name, result, expected):
    if result.returncode or result.stdout != expected:
        raise ValueError(f"{name} failed byte comparison or exited {result.returncode}: {result.stderr[:200]!r}")


def sample(work, cpu, name, expected, siblings=None):
    options = ["--siblings", *map(str, siblings), "--"] if siblings else []
    cmd = ["taskset", "-c", str(cpu), work / "sample", *options, *command(work, name, work)]
    p = subprocess.run(cmd, capture_output=True, timeout=130)
    check_output(name, p, expected)
    lines = p.stderr.splitlines()
    if not lines or (not siblings and len(lines) != 1):
        raise ValueError(f"Unexpected timing launcher output for {name}")
    ns, kib, switches, blocks = isolation.decode_fields(lines[0], 4)
    if ns == 0 or not valid_rss(kib or None, os.sysconf("SC_PAGE_SIZE"), limit=MAX_RSS_KIB):
        raise ValueError(f"{name} exceeded the RSS limit or failed timing: {ns} ns, {kib} KiB")
    row = dict(program=name, ns=ns, peak_kib=kib or None, involuntary_switches=switches, input_blocks=blocks)
    if siblings:
        row["sibling_counters"] = isolation.decode(lines[1:], siblings)
    return row


def memory_sample(work, cpu, name, expected):
    # Let the child inherit the pin so /proc observes the workload process directly.
    previous = os.sched_getaffinity(0)
    os.sched_setaffinity(0, {cpu})
    try:
        result, peak = vmhwm(command(work, name, work), cwd=None, timeout=120)
    finally:
        os.sched_setaffinity(0, previous)
    check_output(name, result, expected)
    if not valid_rss(peak, os.sysconf("SC_PAGE_SIZE"), limit=MAX_RSS_KIB):
        raise ValueError(f"{name} exceeded the RSS limit or failed observation: {peak} KiB VmHWM")
    return peak


def verify(work, info):
    recorded = info.get("runtime")
    if recorded is None:
        raise ValueError("Missing runtime receipt. Run prepare again.")
    if set(info["programs"]) != set(PROGRAMS):
        raise ValueError("Incomplete program set")
    if info["stream_bytes"] != sum(info["inputs"][f]["bytes"] for f in fixtures.INPUTS[1:]):
        raise ValueError("Incorrect stream size")
    verify_prepared_qq(work, info, HERE / SOURCES["qq"][0])
    if snapshot() != info["sources"] or inputs(work) != info["inputs"]:
        raise ValueError("Source, input or reference changed since prepare")
    if digest(work / "sample") != info["launcher_sha256"]:
        raise ValueError("Timing launcher changed since prepare")
    for name in PROGRAMS:
        if digest(work / "bin" / name) != info["programs"][name]["sha256"]:
            raise ValueError(f"Executable changed since prepare: {name}")
    if runtime_identity(work) != recorded:
        raise ValueError("Runtime libraries or launch settings changed since prepare")


def host(cpu):
    cpuinfo = Path("/proc/cpuinfo").read_text().splitlines()
    model = next(s.split(":", 1)[1].strip() for s in cpuinfo if s.startswith("model name"))
    topo = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
    governor = topo.parent / "cpufreq/scaling_governor"
    return dict(model=model, kernel=platform.release(), arch=platform.machine(), cpu=cpu,
                governor=governor.read_text().strip() if governor.is_file() else None,
                siblings=(topo / "thread_siblings_list").read_text().strip(), gomaxprocs=1,
                clock_ticks=os.sysconf("SC_CLK_TCK"), pagesize=os.sysconf("SC_PAGE_SIZE"))


def topology(machine):
    return dict(cpus=[machine["cpu"]], siblings=[machine["siblings"]], clock_ticks=machine["clock_ticks"])


def assess(rounds, machine, missing_rss=()):
    # Warmups populate the file cache. Only timed children must have zero block input.
    rows = [dict(index=i, samples=[dict(s, name=s["program"]) for s in batch]) for i, batch in enumerate(rounds)]
    verdict = isolation.assess(rows, topology(machine))
    reads = [dict(round=i + 1, program=s["program"], blocks=s["input_blocks"])
             for i, batch in enumerate(rounds) for s in batch if s["input_blocks"]]
    if reads:
        if verdict["status"] == "qualified":
            verdict["reason"] = "A timed child reported block input"
        verdict.update(status="diagnostic", reads=reads)
    if missing_rss:
        if verdict["status"] == "qualified":
            verdict["reason"] = "Missing " + ", ".join(missing_rss)
        verdict.update(status="diagnostic", missing_rss=missing_rss)
    return verdict


def measure(args):
    work = args.directory.resolve()
    if args.cpu not in os.sched_getaffinity(0):
        raise ValueError("Choose a CPU in the allowed affinity mask")
    if args.rounds < BLOCK or args.rounds % BLOCK:
        raise ValueError(f"Use complete blocks of {BLOCK} rounds")
    path = args.json or work / "results.json"
    if path.exists():
        raise ValueError(f"Refusing to overwrite {path}")
    info = parse_build_json((work / "prepared.json").read_bytes())
    verify(work, info)
    expected = (work / "expected.out").read_bytes()
    info["host"] = host(args.cpu)
    siblings = isolation.siblings(topology(info["host"]))
    info["driver_scheduler"] = runtime.driver_scheduler()

    def launch(operation, name, *extra):
        runtime.check_driver_scheduler(info["driver_scheduler"])
        result = operation(work, args.cpu, name, expected, *extra)
        runtime.check_driver_scheduler(info["driver_scheduler"])
        return result

    info["labels"] = LABELS
    info["started_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    warmup, rows = even_blocks(PROGRAMS, args.rounds // len(PROGRAMS))
    info["warmup"] = [launch(sample, name) for name in warmup]
    rounds = []
    for i, row in enumerate(rows):
        rounds.append([launch(sample, name, siblings) for name in row])
        print(f"Completed round {i + 1}/{args.rounds}", flush=True)
    memory = {name: launch(memory_sample, name) for name in PROGRAMS}
    verify(work, info)
    if host(args.cpu) != info["host"]:
        raise ValueError("Measurement host changed during the run")
    info["rounds"] = rounds
    info["vmhwm_kib"] = memory
    full = info["stream_bytes"] >= MIN_BYTES
    # Keep the completed rounds when Linux could not report a required reading.
    missing = [f"{s['program']} warmup RSS" for s in info["warmup"] if full and s["peak_kib"] is None]
    result = {}
    for name in PROGRAMS:
        observations = [s for row in rounds for s in row if s["program"] == name]
        ms = [s["ns"] / 1e6 for s in observations]
        q1, median, q3 = statistics.quantiles(ms, n=4, method="inclusive")
        peaks = [s["peak_kib"] for s in observations]
        if full and None in peaks:
            missing.append(f"{name} peak RSS")
        if memory[name] is None and (full or args.require_isolation):
            missing.append(f"{name} separate VmHWM")
        result[name] = dict(median_ms=median, q1_ms=q1, q3_ms=q3, iqr_ms=q3-q1,
                            mib_s=info["stream_bytes"] * 1000 / (1024**2 * median),
                            peak_kib=max(peaks) if None not in peaks else None, vmhwm_kib=memory[name])
    info["summary"] = result
    info["full_size"] = full
    info["cpu_isolation"] = assess(rounds, info["host"], missing)
    with path.open("x") as out:
        json.dump(info, out, indent=2)
        out.write("\n")
    if info["cpu_isolation"]["status"] != "qualified":
        print(f"Diagnostic only. {info['cpu_isolation']['reason']}. See {path}")
        return int(bool(missing) or args.require_isolation)
    print("Full workload" if full else "Small smoke run below 500 MiB")
    print("program           median_ms    IQR_ms     MiB/s  wait4_KiB  VmHWM_KiB"
          "      bytes  build_s  prod_o200k")
    for name, row in result.items():
        exe = info["programs"][name]
        tokens = info["sizes"][exe["source"]]["prod_o200k"]
        print(f"{LABELS[name]:17} {row['median_ms']:9.2f} {row['iqr_ms']:9.2f}"
              f" {row['mib_s']:9.2f} {row['peak_kib'] or 'n/a':>10} {row['vmhwm_kib'] or 'n/a':>10}"
              f" {exe['bytes']:10} {exe['compile_ns']/1e9:8.3f} {tokens:11}")
    print("Each program has test_o200k = 0 for language-specific tests.")
    print(f"Shared fixture and oracle use {info['sizes']['shared_fixture_o200k']} o200k_base tokens")
    print(f"qq_pretty_prod_o200k = {info['sizes']['qq']['qq_pretty_prod_o200k']}")
    print(path)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    smoke = sub.add_parser("check", help="build qq in release mode and run the shared controls")
    prep = sub.add_parser("prepare", help="build all programs and generate a reference result")
    for parser in (smoke, prep):
        parser.add_argument("--qq", type=Path, default=os.environ.get("QQ_BIN", ROOT / "bin/qq"))
    prep.add_argument("directory", type=Path)
    prep.add_argument("--cdeps", type=Path, help="pre-downloaded, digest-checked C sources")
    prep.add_argument("--rows", type=int, default=7_000_000)
    prep.add_argument("--services", type=int, default=4096)
    prep.add_argument("--seed", type=int, default=139)
    timing = sub.add_parser("measure", help="run and verify an existing preparation")
    timing.add_argument("directory", type=Path)
    timing.add_argument("--cpu", type=int, required=True)
    timing.add_argument("--rounds", type=int, default=BLOCK, help=f"positive multiple of {BLOCK} (default {BLOCK})")
    timing.add_argument("--json", type=Path, help="new output path, defaults to DIRECTORY/results.json")
    timing.add_argument("--require-isolation", action="store_true",
                        help="exit unsuccessfully after saving a diagnostic measurement")
    args = p.parse_args()
    linux = platform.system() == "Linux"
    machine = platform.machine()
    if args.command == "check":
        if not linux or machine not in ("x86_64", "aarch64", "arm64"):
            p.error("Checking qq-data requires Linux x86-64 or ARM64")
    elif not linux or machine != "x86_64":
        p.error("The pilot currently measures Linux x86-64")
    os.environ["GOMAXPROCS"] = "1"
    if args.command == "measure":
        return measure(args)
    elif args.command == "prepare":
        prepare(args, args.qq.resolve())
    else:
        with tempfile.TemporaryDirectory() as tmp:
            programs, _, _ = qq_build(Path(tmp), args.qq.resolve())
            check(Path(tmp), programs)


if __name__ == "__main__":
    raise SystemExit(main())
