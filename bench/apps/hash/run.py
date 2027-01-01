#!/usr/bin/env python3
"""Build, check and measure the streaming qq-hash flagship workload."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import hash_report
import hash_isolation
from fixtures import EXPECTED, LINUX_VARIANTS, prepared_fixture, require_directory
from fixtures import MANIFEST_UMASK, check_release, check_worker_count, manifest_matches, seed_manifest
from hash_build import (GRAPH_COUNTS, HERE, REPO, ROOT_CHECKS, build_all, execute, go_toolchain, host_info, online_cpus,
                        qq_command, runtime_libraries, source_snapshot, source_tokens, verify_qq_build)
from hash_references import (GROUPS, REFERENCE_MANIFEST, binary_files, copy_references, read_references,
                             valid_library_records, verify_references)
from hash_report import digest, tree_fingerprint
from hash_schedule import MODES, check_rounds, schedule, schedule_name, schedule_seed, treatments

from apps.flagship import (check_compiler, check_qq, checkpoint, identity_json, mount_identity, source_revision,
                           rss_page_size, valid_mount_records, valid_rss, vmhwm)
from apps.runtime import check_driver_scheduler, driver_scheduler, validate_driver_scheduler

BIN_NAMES = GROUPS["full"]
BLOCK = len(BIN_NAMES) * len(MODES)
VARIANTS = tuple(EXPECTED)


def hash_command(work, binary, root, dst, workers, mode):
    # The directory walker stores every joined path. Keep the caller's prefix out of the workload.
    return [binary.relative_to(work), root.relative_to(work), dst.relative_to(work), str(workers), mode]


def run_binary(work, binary, root, dst, workers, mode, timeout=60, env=None, *, siblings=()):
    command = hash_command(work, binary, root, dst, workers, mode)
    return hash_isolation.run_timer([work / "timer", *command], siblings=siblings, timeout=timeout,
                                    env=env, umask=MANIFEST_UMASK)


def check_bad_modes(work, binary, dst):
    expected = b"invalid-mode-preserves-output"
    dst.write_bytes(expected)
    with dst.open("rb") as previous:
        before = os.fstat(previous.fileno())
        for mode in ("durable", "--sync", ""):
            cmd = hash_command(work, binary, work / "tree/edge", dst, 1, mode)
            failed = subprocess.run(cmd, cwd=work, capture_output=True, timeout=20, umask=MANIFEST_UMASK)
            if (failed.returncode <= 0 or not os.path.samestat(before, dst.lstat()) or
                    not manifest_matches(dst, expected) or list(dst.parent.iterdir()) != [dst]):
                raise AssertionError((binary.name, mode, failed.returncode, "invalid mode rejection failed"))


def check_all(work, programs):
    bins = {name: work / "bin" / name for name in programs}
    cases = (("edge", 1), ("edge", 2), ("small", 1), ("small", 2), ("large", 1))
    for variant in LINUX_VARIANTS:
        if (work / "reference" / f"{variant}.manifest").is_file():
            cases += ((variant, 2),)
    with tempfile.TemporaryDirectory(dir=work) as td:
        directory = Path(td)
        dst = directory / "manifest"
        for name, binary in bins.items():
            for variant, workers in cases:
                root = work / "tree" / variant
                expected = (work / "reference" / f"{variant}.manifest").read_bytes()
                for mode in MODES:
                    previous = seed_manifest(dst, b"old-manifest")
                    timeout = 600 if variant == "large" else 60
                    metrics = run_binary(work, binary, root, dst, workers, mode, timeout)
                    if not manifest_matches(dst, expected, previous) or list(directory.iterdir()) != [dst]:
                        raise AssertionError((name, variant, workers, mode, metrics))
            check_bad_modes(work, binary, dst)
    from fixtures import check_path_controls, check_worker_fallback
    check_path_controls(work, bins, MODES, work / "tree" / "edge",
                        (work / "reference" / "edge.manifest").read_bytes())
    check_worker_fallback(work, bins, run_binary, MODES)
    print(f"{len(bins)} binaries match the prepared references and pass path controls in both modes",
          flush=True)


def check(args):
    qq = args.qq.resolve()
    check_qq(qq, HERE / "hash.qq", cutover=args.safety_cfg_cutover)
    with tempfile.TemporaryDirectory(prefix="qq-hash-") as directory:
        work = Path(directory).resolve()
        (work / "bin").mkdir()
        child = dict(os.environ, QQ_STD=str(REPO / "std"), QQ_CACHE=str(work / "cache"), TMPDIR=str(work))
        execute(qq_command(qq, REPO, work), cwd=HERE, env=child)
        check_release(work, work / "bin" / "qq", MODES)
    print("qq passed manifest checks with 1, 2 and 64 requested workers and path checks in both modes")


def prepare(args):
    programs = GROUPS[args.group]
    donor = args.reuse_references
    local = set(args.build_reference)
    reused = tuple(name for name in programs[1:] if name not in local) if donor else ()
    if local and (not donor or len(local) != len(args.build_reference)
                  or not local <= set(programs[1:]) or not reused):
        raise ValueError("--build-reference needs a donor and distinct group members, with at least one reused")

    work = args.work.resolve()
    if donor and any(work.is_relative_to((donor / "tree" / name).resolve()) for name in VARIANTS):
        raise ValueError("prepare requires a work directory outside the donor fixtures")
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        raise ValueError("prepare requires an empty work directory")
    qq = args.qq.resolve()
    compiler = digest(qq)
    sources = source_snapshot()
    built = tuple(name for name in programs if name not in reused)
    go = go_toolchain() if "go" in built else None
    if donor:
        host = host_info(programs, built=built, go=go)
        raw, rows = read_references(donor, reused, sources, host)
    safety = check_qq(qq, HERE / "hash.qq")
    counts = source_tokens(qq, programs)
    metadata = build_all(work, qq, built, go=go)
    if donor:
        copy_references(donor, work, rows)
        metadata.update(rows)
        with (work / REFERENCE_MANIFEST).open("xb") as receipt:
            receipt.write(raw)
    else:
        host = host_info(programs, go=go)
    info = {**counts, "base": source_revision(), "group": args.group,
            "sources": sources, "binaries": metadata, "fixtures": {}, "host": host,
            "host_cpus": online_cpus(), "build_cpus": sorted(os.sched_getaffinity(0)),
            "qq_compiler": {"name": args.qq.name,
                            "sha256": compiler,
                            "version": execute([args.qq.resolve(), "--version"]).strip()},
            "timer_sha256": digest(work / "timer")}
    if local:
        info["build_references"] = list(built[1:])
    info["qq_safety"] = {key: safety[key] for key in ROOT_CHECKS + GRAPH_COUNTS}
    if donor:
        verified_binaries(work, info, live_runtime=True)
    from fixtures import prepare as make_fixtures
    info["fixtures"] = make_fixtures(work, linux_archive=args.linux_archive, linux_all_archive=args.linux_all_archive)
    check_all(work, programs)
    if compiler != digest(qq):
        raise ValueError("qq changed during preparation")
    verified_binaries(work, info, live_runtime=True)
    (work / "prepared.json").write_text(json.dumps(info, indent=2) + "\n")
    print(f"prepared {work}", flush=True)


def verified_binaries(work, info, *, live_runtime):
    if source_snapshot() != info["sources"] or digest(work / "timer") != info["timer_sha256"]:
        raise ValueError("source or timer changed after prepare")
    programs = GROUPS.get(info.get("group", "full"))
    if not programs or set(info["binaries"]) != set(programs):
        raise ValueError("prepared binary set mismatch")
    verify_qq_build(work, info)
    verify_references(work, info)
    for name in programs:
        details = info["binaries"][name]
        path, _ = binary_files(work, name, details)
        saved_libraries = details.get("runtime_libraries")
        if not valid_library_records(saved_libraries):
            raise ValueError(f"invalid recorded runtime libraries: {name}")
        if live_runtime and runtime_libraries(path, cwd=work) != saved_libraries:
            raise ValueError(f"runtime libraries changed after prepare: {name}")
    return {name: details["sha256"] for name, details in info["binaries"].items()}


def verified_reference(work, info, variant):
    fixture = prepared_fixture(info["fixtures"], variant)
    tree = require_directory(work / "tree")
    actual = hash_report.tree_metadata(tree / variant)
    if any(actual[key] != fixture.get(key) for key in ("tree_sha256", "content_sha256")):
        raise ValueError(f"input tree changed after prepare: {variant}")
    expected = (work / "reference" / f"{variant}.manifest").read_bytes()
    if hashlib.sha256(expected).hexdigest() != fixture.get("manifest_sha256"):
        raise ValueError(f"reference manifest changed after prepare: {variant}")
    actual["manifest_bytes"] = len(expected)
    for key in ("files", "input_bytes", "manifest_bytes"):
        if type(fixture.get(key)) is not int or fixture[key] != actual[key]:
            raise ValueError(f"prepared {key} disagrees with fixture: {variant}")
    return expected


def prepared_state(work, *, live_runtime):
    raw = (work / "prepared.json").read_bytes()
    info = hash_report.parse_record(raw)
    host_cpus = info.get("host_cpus")
    host = info.get("host")
    settings = host.get("runtime_settings_sha256") if isinstance(host, dict) else None
    if (not isinstance(host_cpus, list) or not host_cpus or
            any(type(cpu) is not int or cpu < 0 for cpu in host_cpus) or
            host_cpus != sorted(set(host_cpus)) or
            not isinstance(settings, str) or not re.fullmatch(r"[0-9a-f]{64}", settings)):
        raise ValueError("prepared host metadata is invalid")
    return info, {"group": info.get("group", "full"),
                  "prepared_sha256": hashlib.sha256(raw).hexdigest(), "sources": info["sources"],
                  "base": info["base"], "qq_compiler": info["qq_compiler"],
                  "binary_sha256": verified_binaries(work, info, live_runtime=live_runtime)}


def thread_environment(group, workers):
    programs = GROUPS[group]
    settings = {"go": "GOMAXPROCS", "blood": "BLOOD_THREADS"}
    overrides = {key: str(workers) for name, key in settings.items() if name in programs}
    if "rust" in programs:
        # Keep the standard worker stack size. A null value records an unset override.
        overrides["RUST_MIN_STACK"] = None
    return overrides


def storage(root, output):
    return {"input_root": mount_identity(root), "output": mount_identity(output)}


def measure(args):
    pause = getattr(args, "pause_file", None)
    checkpoint(pause)
    work = args.work.resolve()
    if (not 1 <= args.workers <= 64 or len(args.cpus) != args.workers or
            len(set(args.cpus)) != len(args.cpus) or not set(args.cpus) <= os.sched_getaffinity(0)):
        raise ValueError("requested CPUs are unavailable")
    os.sched_setaffinity(0, args.cpus)
    effective_cpus = sorted(os.sched_getaffinity(0))
    variant = args.variant
    root = work / "tree" / variant
    info, state = prepared_state(work, live_runtime=True)
    check_compiler(info["qq_compiler"]["sha256"])
    cases = treatments(state["group"])
    size = len(cases)
    rounds = args.rounds if args.rounds is not None else ((9 + size - 1) // size) * size
    check_rounds(rounds, size)
    fixture = prepared_fixture(info["fixtures"], variant)
    check_worker_count(args.workers, fixture.get("files"))
    if effective_cpus != sorted(args.cpus):
        raise ValueError("effective CPUs disagree with requested affinity")
    topology = hash_isolation.read_topology(effective_cpus)
    siblings = hash_isolation.sibling_cpus(effective_cpus, topology, info["host_cpus"])
    programs = GROUPS[state["group"]]
    built = tuple(name for name in programs if "reference_build" not in info["binaries"][name])
    measurement_host = host_info(programs, built=built)
    if measurement_host["runtime_settings_sha256"] != info["host"]["runtime_settings_sha256"]:
        raise ValueError("runtime settings changed after prepare")
    if identity_json(measurement_host) != identity_json(info["host"]):
        raise ValueError("measurement host differs from prepared host")
    expected = verified_reference(work, info, variant)
    seed = schedule_seed(variant, args.workers, rounds)
    report = {**state, "variant": variant, "workers": args.workers, "cpus": effective_cpus,
              "rounds": rounds, "schedule": schedule_name(size), "seed": seed, "host": measurement_host,
              "reference_sha256": fixture["manifest_sha256"],
              "input_bytes": fixture["input_bytes"], "samples": [], "vmhwm_kib": {}}

    # Preparation and measurement may have different priorities. Every timed child inherits this one.
    report["driver_scheduler"] = driver_scheduler()

    def check_placement():
        check_driver_scheduler(report["driver_scheduler"])
        if sorted(os.sched_getaffinity(0)) != effective_cpus:
            raise ValueError("CPU affinity changed during measurement")
        if hash_isolation.read_topology(effective_cpus) != topology:
            raise ValueError("CPU topology changed during measurement")

    report["cpu_topology"] = topology
    overrides = thread_environment(state["group"], args.workers)
    report["thread_environment"] = overrides
    report["manifest_umask"] = f"{MANIFEST_UMASK:04o}"
    child_env = {key: value for key, value in {**os.environ, **overrides}.items() if value is not None}
    warmup, rows = schedule(rounds, seed, size)
    with tempfile.TemporaryDirectory(dir=work) as td:
        dst = Path(td) / "manifest"
        report["storage"] = storage(root, dst.parent)
        for index in warmup:
            checkpoint(pause)
            name, mode = cases[index]
            previous = seed_manifest(dst, b"warmup")
            cmd = hash_command(work, work / "bin" / name, root, dst, args.workers, mode)
            check_placement()
            done, peak = vmhwm(cmd, cwd=work, timeout=180, env=child_env, umask=MANIFEST_UMASK)
            check_placement()
            if (done.returncode or done.stdout or done.stderr or not manifest_matches(dst, expected, previous) or
                    list(Path(td).iterdir()) != [dst]):
                raise AssertionError((name, mode, "warmup failed", done.stderr))
            hash_report.validate_vmhwm(peak, variant, rss_page_size(measurement_host),
                                       require_isolation=args.require_isolation)
            report["vmhwm_kib"].setdefault(name, {})[mode] = peak
        for round_no, row in enumerate(rows):
            for position, index in enumerate(row):
                checkpoint(pause)
                name, mode = cases[index]
                previous = seed_manifest(dst, b"previous")
                check_placement()
                sample = run_binary(work, work / "bin" / name, root, dst, args.workers, mode,
                                    timeout=180, env=child_env, siblings=siblings)
                check_placement()
                if not manifest_matches(dst, expected, previous) or list(Path(td).iterdir()) != [dst]:
                    raise AssertionError((round_no, name, mode, "incorrect manifest or temporary leak"))
                sample.update(round=round_no, position=position, binary=name, mode=mode)
                report["samples"].append(sample)
        checkpoint(pause)
        check_placement()
        if storage(root, dst.parent) != report["storage"]:
            raise ValueError("measurement mounts changed while sampling")
    validate_sample_coverage(report, require_isolation=args.require_isolation)
    verdict = hash_isolation.assess(report)
    if digest(work / "prepared.json") != state["prepared_sha256"]:
        raise ValueError("prepared metadata changed during measurement")
    verified_binaries(work, info, live_runtime=True)
    verified_reference(work, info, variant)
    if args.require_isolation or "first_high_rss" in verdict:
        try:
            hash_isolation.require_qualified(verdict, f"{variant}-w{args.workers}")
        except ValueError as error:
            hash_isolation.save_diagnostic(work, report, error)
            raise
    checkpoint(pause)
    result_name = hash_report.write_report(work, report)
    print(work / "results" / result_name)
    if hash_isolation.announce(verdict):
        hash_report.print_summary(report, programs, MODES)


def validate_sample_coverage(data, *, require_isolation=False):
    rounds, workers = data.get("rounds"), data.get("workers")
    cpus = data.get("cpus")
    samples = data.get("samples")
    cases = treatments(data.get("group"))
    size = len(cases)
    if data.get("manifest_umask") != f"{MANIFEST_UMASK:04o}":
        raise ValueError("manifest umask does not match the timed launch")
    check_rounds(rounds, size)
    validate_driver_scheduler(data.get("driver_scheduler"))
    if type(workers) is not int or not 1 <= workers <= 64 or not isinstance(samples, list):
        raise ValueError("invalid worker count or sample list")
    if data.get("thread_environment") != thread_environment(data["group"], workers):
        raise ValueError("runtime thread settings disagree with workers")
    mounts = data.get("storage")
    if not isinstance(mounts, dict) or set(mounts) != {"input_root", "output"}:
        raise ValueError("missing measurement mounts")
    if not valid_mount_records(mounts.values()):
        raise ValueError("invalid measurement mount metadata")
    page_size = rss_page_size(data.get("host", {}))
    memory = data.get("vmhwm_kib")
    if not isinstance(memory, dict) or set(memory) != set(GROUPS[data["group"]]):
        raise ValueError("missing VmHWM measurements")
    for readings in memory.values():
        if not isinstance(readings, dict) or set(readings) != set(MODES):
            raise ValueError("missing VmHWM measurements")
        for value in readings.values():
            hash_report.validate_vmhwm(value, data["variant"], page_size, require_isolation=require_isolation)
    if (not isinstance(cpus, list) or len(cpus) != workers or
            any(type(cpu) is not int or cpu < 0 for cpu in cpus) or cpus != sorted(set(cpus))):
        raise ValueError("invalid CPU metadata")
    if len(samples) != rounds * size:
        raise ValueError("result has the wrong sample count")
    seed = schedule_seed(data["variant"], workers, rounds)
    if data.get("schedule") != schedule_name(size) or type(data.get("seed")) is not int or data["seed"] != seed:
        raise ValueError("schedule metadata mismatch")
    _, rows = schedule(rounds, seed, size)
    seen_slots = set()
    by_round = {round_no: set() for round_no in range(rounds)}
    treatment_positions = {(name, mode): [0] * size for name, mode in cases}
    for sample in samples:
        if not isinstance(sample, dict):
            raise ValueError("invalid timing sample")
        if "vmhwm_kib" in sample:
            raise ValueError("VmHWM must be measured separately from timed samples")
        round_no, position = sample.get("round"), sample.get("position")
        treatment = (sample.get("binary"), sample.get("mode"))
        if (type(round_no) is not int or round_no not in by_round or type(position) is not int or
                not 0 <= position < size or treatment not in treatment_positions):
            raise ValueError("invalid sample label")
        if treatment != cases[rows[round_no][position]]:
            raise ValueError("sample treatment disagrees with its scheduled position")
        slot = (round_no, position)
        if slot in seen_slots or treatment in by_round[round_no]:
            raise ValueError("duplicate sample position or treatment")
        seen_slots.add(slot)
        by_round[round_no].add(treatment)
        treatment_positions[treatment][position] += 1
        # The timer prints signed elapsed nanoseconds and signed getrusage counters.
        if (type(sample.get("ns")) is not int or not 0 < sample["ns"] < 1 << 63 or
                sample.get("rss_kib") is None or not valid_rss(sample["rss_kib"], page_size, limit=1 << 63) or
                any(type(sample.get(key)) is not int or not 0 <= sample[key] < 1 << 63
                    for key in ("minor_faults", "input_blocks"))):
            raise ValueError("invalid sample measurement")
    expected_treatments = set(cases)
    if any(treatments_seen != expected_treatments for treatments_seen in by_round.values()):
        raise ValueError("round is missing a treatment")
    expected_per_position = rounds // size
    if any(count != expected_per_position
           for counts in treatment_positions.values() for count in counts):
        raise ValueError("treatment position coverage is not balanced")


def report(args):
    work = args.work.resolve()
    prepared, state = prepared_state(work, live_runtime=False)
    checked = set()
    results = []
    diagnostic = getattr(args, "diagnostic", None)
    inputs = {}
    records = hash_report.read_reports(hash_isolation.report_directory(work, diagnostic), inputs=inputs)
    for name, data in records:
        variant = data.get("variant")
        if variant not in VARIANTS:
            raise ValueError(f"invalid result variant in {name}")
        if Path(name).stem != f"{variant}-w{data.get('workers')}":
            raise ValueError(f"result filename mismatch in {name}")
        fixture = prepared_fixture(prepared["fixtures"], variant)
        expected = dict(state, host=prepared["host"], reference_sha256=fixture["manifest_sha256"],
                        input_bytes=fixture["input_bytes"])
        for key, value in expected.items():
            if key not in data or identity_json(data[key]) != identity_json(value):
                raise ValueError(f"{key} mismatch in {name}")
        validate_sample_coverage(data, require_isolation=args.require_isolation)
        hash_isolation.sibling_cpus(data["cpus"], data.get("cpu_topology"), prepared["host_cpus"])
        check_worker_count(data["workers"], fixture.get("files"))
        if variant not in checked:
            verified_reference(work, prepared, variant)
            checked.add(variant)
        verdict = hash_isolation.assess(data)
        if diagnostic is not None and verdict["status"] != "diagnostic":
            raise ValueError(f"{name} did not fail the isolation checks")
        if args.require_isolation or (diagnostic is None and "first_high_rss" in verdict):
            hash_isolation.require_qualified(verdict, name)
        results.append((name, data, verdict))
    # Rechecking every input tree can take longer than publishing a new result pair.
    with redirect_stdout(StringIO()) as text:
        print_results(prepared, results)
    hash_report.verify_report_inputs(hash_isolation.report_directory(work, diagnostic), inputs)
    if digest(work / "prepared.json") != state["prepared_sha256"]:
        raise ValueError("prepared.json changed during replay")
    print(text.getvalue(), end="")


def print_results(prepared, results):
    for path, data, verdict in results:
        host, mounts = data["host"], data["storage"]
        print(f"{Path(path).stem} ref={data['reference_sha256']} rounds={data['rounds']} cpus={data['cpus']} "
              f"host={host['cpu_model']} {host['system']} input_fs={mounts['input_root']['filesystem']} "
              f"output_fs={mounts['output']['filesystem']}")
        if hash_isolation.announce(verdict):
            hash_report.print_summary(data, GROUPS[data["group"]], MODES)
    hash_report.print_preparation(prepared)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    smoke = sub.add_parser("check", help="build qq in release mode and verify small manifests")
    smoke.add_argument("--safety-cfg-cutover", action="store_true", help="also check with the new safety analysis")
    p = sub.add_parser("prepare")
    p.add_argument("work", type=Path)
    p.add_argument("--group", choices=GROUPS, default="full",
                   help="All groups include qq and the OpenSSL and zlib reference. "
                        "Choose go, rust or rust-go to add Go, Rust or both.")
    archive = p.add_mutually_exclusive_group()
    archive.add_argument("--linux-archive", type=Path, help="add selected Linux 6.12 sources and fixture rules")
    archive.add_argument("--linux-all-archive", type=Path, help="add all regular files from linux-6.12.tar.xz")
    p.add_argument("--reuse-references", type=Path, metavar="PREPARED",
                   help="reuse reference executables from a trusted local preparation")
    p.add_argument("--build-reference", action="append", choices=GROUPS["full"][1:], default=[],
                   help="build this reference locally when using --reuse-references. Repeat for each local build")
    for builder in (smoke, p):
        builder.add_argument("--qq", type=Path, default=Path(os.environ.get("QQ_BIN", REPO / "bin" / "qq")))
    timed = sub.add_parser("measure")
    timed.add_argument("work", type=Path)
    timed.add_argument("variant", choices=VARIANTS)
    timed.add_argument("--workers", type=int, choices=range(1, 65), default=1)
    timed.add_argument("--cpus", type=lambda s: [int(x) for x in s.split(",")], default=[28])
    timed.add_argument("--rounds", type=int, help="at least nine and a multiple of twice the number of programs")
    timed.add_argument("--pause-file", type=Path,
                       help="exit 75 between verified jobs while this file is present")
    replay = sub.add_parser("report")
    replay.add_argument("work", type=Path)
    replay.add_argument("--diagnostic", metavar="NAME",
                        help="replay a rejected measurement from the named directory under work")
    for command in (timed, replay):
        command.add_argument("--require-isolation", action="store_true",
                             help="require separate VmHWM, passing sibling CPU checks and no timed block input")
    args = parser.parse_args()
    {"check": check, "prepare": prepare, "measure": measure, "report": report}[args.action](args)


if __name__ == "__main__":
    main()
