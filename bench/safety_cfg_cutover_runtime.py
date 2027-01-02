#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compare ordinary and SCFG-only execution for singleton matrix fixtures."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from functools import partial
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import TemporaryDirectory

if __package__:
    from .cases import Case
    from .direct_host import matches_target, unique_fields, verified_artifact
    from .safety_cfg_cutover import ROOT, fixture_cases
    from .safety_matrix_eval import _host_profile, _parse_trap, runtime_env, runtime_stderr
    from .scfg_cutover_evidence import runtime_manifest, sdk_digest, sdk_identity
    from .scfg_cutover_report import GateError, check_report
else:
    from cases import Case
    from direct_host import matches_target, unique_fields, verified_artifact
    from safety_cfg_cutover import ROOT, fixture_cases
    from safety_matrix_eval import _host_profile, _parse_trap, runtime_env, runtime_stderr
    from scfg_cutover_evidence import runtime_manifest, sdk_digest, sdk_identity
    from scfg_cutover_report import GateError, check_report

MODE = "--safety-cfg-cutover"
PREFIX = b"safety-cfg-cutover: "
STAGES = ("stage0", "selfhost")
MODES = ("ordinary", "cutover")


def require(condition, message):
    if not condition:
        raise GateError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def decode(raw):
    return raw.decode("utf-8", errors="replace")


def codegen_receipt(stderr, stage, cutover, *, validate=True):
    """Return compiler evidence and preserve every stderr line outside the marker."""
    markers, remaining = [], []
    for line in stderr.splitlines(keepends=True):
        if line.startswith(PREFIX):
            markers.append(json.loads(line.removeprefix(PREFIX), object_pairs_hook=unique_fields))
        else:
            remaining.append(line)
    require(len(markers) == int(cutover), f"expected {int(cutover)} {stage} checker receipts, got {len(markers)}")
    marker = markers[0] if cutover else None
    if cutover:
        require(isinstance(marker, dict) and marker.get("stage") == stage, "wrong checker stage in receipt")
        if validate:
            require(marker.get("frontend_ok") is True, "frontend rejected before SCFG code generation")
            check_report({"ok": True, "safety_cfg_cutover": marker}, 0, require_solver_work=True)
    return marker, b"".join(remaining)


@dataclass(frozen=True)
class Profile:
    name: str
    requested_flags: tuple[str, ...]
    stage: str
    flags: tuple[str, ...] = ()
    runner: tuple[str, ...] = ()
    excluded: str = ""

    @property
    def target(self):
        return self.flags[1] if self.flags else None

    @property
    def target_coverage(self):
        if self.excluded:
            return "delegated" if self.excluded == "delegates to Selfhost" else "unavailable"
        return "exact" if self.target == self.requested_flags[1] else "substituted"


def profiles(case):
    require(bool(case.profiles), f"{case.name} has no runtime profiles")
    require(len({name for name, _ in case.profiles}) == len(case.profiles), f"duplicate profiles in {case.name}")
    for name, flags in case.profiles:
        require(len(flags) >= 2 and flags[0] == "-t" and flags[1] in ("interp", "native", "aarch64"),
                f"unsupported matrix profile {name}: {flags}")
        for stage in STAGES:
            if stage == "stage0" and flags[1] == "aarch64":
                yield Profile(name, flags, stage, excluded="delegates to Selfhost")
            else:
                resolved = _host_profile(name, flags, case.requires_extern)
                if resolved is None:
                    yield Profile(name, flags, stage, excluded="no host runner for this profile")
                else:
                    _, resolved_flags, runner = resolved
                    yield Profile(name, flags, stage, resolved_flags, runner)


def fixture(case, directory):
    directory = directory.resolve()
    source = case.src_rel if case.extra_files else case.name + ".qq"
    for relative, code in (*case.extra_files, (source, case.code)):
        path = (directory / relative).resolve()
        require(path.is_relative_to(directory) and not path.exists(), f"invalid fixture path {relative}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, encoding="utf-8")
    return directory / source


def invoke(row, label, command, cwd, env, timeout):
    command = list(map(str, command))
    entry = row[label] = {"command": command}
    try:
        result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        entry["timed_out"] = True
        raise GateError(f"{label} timed out after {timeout:g}s") from error
    entry.update(exit=result.returncode, stdout_tail=decode(result.stdout[-2000:]),
                 stderr_tail=decode(result.stderr[-4000:]))
    return entry, result


def normalize_output(output, work):
    return output.replace(os.fsencode(work), b"<work>")


def run_mode(row, profile, binary, case, work, sdk, cutover, timeout):
    work = work.resolve()
    directory = work / "fixture"
    source = fixture(case, directory)
    mode = [MODE] if cutover else []
    cache, temp = work / "cache", work / "tmp"
    cache.mkdir()
    temp.mkdir()
    env = dict(os.environ, QQ_STD=str(sdk), QQ_NO_CACHE="1", QQ_CACHE_DIR=str(cache), TMPDIR=str(temp))
    env = runtime_env(env)
    if profile.target == "interp":
        step, result = invoke(row, "run", [binary, "run", *mode, *profile.flags, source], directory, env, timeout)
        step["checker"], stderr = codegen_receipt(result.stderr, profile.stage, cutover)
        diagnostic, framed = runtime_stderr(stderr)
    else:
        artifact = work / "program"
        verify = "--verify-output" in profile.flags
        proof = ["--receipt", "-"] if verify else []
        cmd = [binary, "build", *mode, *profile.flags, *proof, "-o", artifact, source]
        step, result = invoke(row, "build", cmd, directory, env, timeout)
        _, framed = runtime_stderr(result.stderr)
        try:
            step["checker"], _ = codegen_receipt(result.stderr, profile.stage, cutover,
                                                 validate=result.returncode == 0)
        except ValueError as error:
            if result.returncode == 0:
                raise
            step["checker_error"] = str(error)
        require(result.returncode == 0, f"build exited {result.returncode}")
        require(artifact.is_file() and os.access(artifact, os.X_OK), "build created no executable artifact")
        data = artifact.read_bytes()
        if verify:
            verified_artifact(result.stdout, artifact, profile.target, "--release" in profile.flags)
        if profile.target != "native":
            require(matches_target(data, profile.target), f"wrong artifact target for {profile.target}")
        step["artifact_sha256"] = hashlib.sha256(data).hexdigest()
        _, result = invoke(row, "run", [*profile.runner, artifact], directory, env, timeout)
        require(digest(artifact) == step["artifact_sha256"], "artifact changed during execution")
        artifact.unlink()
        stderr = result.stderr
        diagnostic = decode(stderr)
    kind = profile.target if profile.target in ("native", "interp", "wasm32-wasi") else "direct"
    trap = _parse_trap(diagnostic, profile=kind, status=result.returncode, framed=framed)
    want = int(case.expected.split(":", 1)[1], 0) if case.expected.startswith("trap:") else None
    row["outcome"] = {"exit": result.returncode, "trap": trap,
                      "stdout_sha256": hashlib.sha256(normalize_output(result.stdout, work)).hexdigest(),
                      "stderr_sha256": hashlib.sha256(normalize_output(stderr, work)).hexdigest()}
    if want is None:
        require(case.expected == "pass" and result.returncode == 0 and trap is None,
                f"expected exit zero, got exit {result.returncode} and trap {trap}")
    else:
        require(result.returncode > 0 and trap == want,
                f"expected controlled trap {want:#x}, got exit {result.returncode} and trap {trap}")


def run_case(case, plan, *, binaries, sdk, directory, timeout):
    workspace = directory / case.name
    rows = []
    common = {}
    for index, profile in enumerate(plan):
        row = asdict(profile)
        rows.append(row)
        if profile.excluded:
            continue
        outcomes = row["modes"] = {}
        for mode in MODES:
            attempt = outcomes[mode] = {"ok": False}
            try:
                run_mode(attempt, profile, binaries[profile.stage], case,
                         workspace / f"run-{index}" / mode, sdk, mode == "cutover", timeout)
                attempt["ok"] = True
            except (ValueError, OSError) as error:
                attempt["error"] = str(error)
        row["ok"] = all(attempt["ok"] for attempt in outcomes.values())
        if row["ok"] and outcomes["ordinary"]["outcome"] != outcomes["cutover"]["outcome"]:
            row.update(ok=False, error="runtime output differs between the two checkers")
        if row["ok"] and profile.target in ("interp", "native"):
            outcome = outcomes["cutover"]["outcome"]
            signature = (outcome["trap"], outcome["stdout_sha256"])
            if common.setdefault(profile.name, signature) != signature:
                row.update(ok=False, error="the compiler stages produced different runtime results")
    missing = sorted(set(STAGES) - {row["stage"] for row in rows if not row["excluded"]})
    return {"case": case.name, "expected": case.expected, "profiles": rows, "stages_missing": missing,
            "ok": not missing and all(row.get("ok") or row["excluded"] for row in rows)}


def counts(plans):
    return {stage: dict(Counter(p.excluded or p.target for plan in plans for p in plan if p.stage == stage))
            for stage in STAGES}


def target_coverage(plans):
    totals = {stage: dict.fromkeys(("exact", "delegated", "substituted", "unavailable"), 0)
              for stage in STAGES}
    for plan in plans:
        for profile in plan:
            totals[profile.stage][profile.target_coverage] += 1
    return totals


def requested_targets_covered(coverage):
    return all(row["substituted"] == row["unavailable"] == 0 for row in coverage.values())


def verify_plans(cases, plans, results):
    require(len(results) == len(cases) == len(plans), "incomplete runtime case inventory")
    for case, plan, result in zip(cases, plans, results):
        require(result["case"] == case.name and len(result["profiles"]) == len(plan), "incomplete runtime profiles")
        for profile, row in zip(plan, result["profiles"]):
            require(all(row.get(key) == value for key, value in asdict(profile).items()), "runtime profile mismatch")
            if not profile.excluded:
                require(set(row["modes"]) == set(MODES), "missing ordinary or cutover execution")


def completed(results, stage):
    totals = Counter(dict.fromkeys(("planned", *MODES), 0))
    for result in results:
        for row in result["profiles"]:
            if row["stage"] == stage and not row["excluded"]:
                totals["planned"] += 1
                for mode, attempt in row["modes"].items():
                    totals[mode] += attempt["ok"]
    return dict(totals)


def execute(report, args, cases, plans, root, out):
    binaries = dict(zip(STAGES, (args.qqc.resolve(strict=True), args.selfhost.resolve(strict=True))))
    require(all(path.is_file() and os.access(path, os.X_OK) for path in binaries.values()), "compiler is unavailable")
    hashes = {stage: digest(path) for stage, path in binaries.items()}
    require(len(set(hashes.values())) == len(STAGES), "compiler executables must have distinct digests")
    sdk = (args.std or root / "std").resolve(strict=True)
    sdk_hash = sdk_digest(sdk)
    require(bool(sdk_hash), "SDK contains no files")
    runner_hash = digest(Path(__file__))
    report["inputs"] = {"compilers": {stage: {"path": str(path), "sha256": hashes[stage]}
                                      for stage, path in binaries.items()},
                        "sdk": sdk_identity(sdk, sdk_hash), "runner_sha256": runner_hash}
    with TemporaryDirectory(prefix="work-", dir=out) as temporary:
        directory = Path(temporary)
        run = partial(run_case, binaries=binaries, sdk=sdk, directory=directory, timeout=args.timeout)
        probe = Case("_probe", "probe", "run", "pass", "main(): assert(2 + 3 == 5)\n",
                     profiles=(("interp", ("-t", "interp")), ("nat-dev", ("-t", "native"))))
        report["probe"] = run(probe, tuple(profiles(probe)))
        require(report["probe"]["ok"], "paired interpreter and native capability probe failed")
        results = report["results"] = []
        with ThreadPoolExecutor(max_workers=min(args.jobs, len(cases))) as executor:
            for result in executor.map(run, cases, plans):
                results.append(result)
                if len(results) % 100 == 0:
                    print(f"Completed {len(results)}/{len(cases)} runtime cases", file=sys.stderr, flush=True)
        verify_plans(cases, plans, results)
    require(all(digest(path) == hashes[stage] for stage, path in binaries.items()), "compiler changed during execution")
    require(sdk_digest(sdk) == sdk_hash, "SDK changed during execution")
    require(digest(Path(__file__)) == runner_hash, "runtime gate changed during execution")
    report["failed"] = sum(not result["ok"] for result in results)
    report["completed"] = {stage: completed(results, stage) for stage in STAGES}
    report["ok"] = report["failed"] == 0 and all(
        plan["planned"] > 0 and all(plan[mode] == plan["planned"] for mode in MODES)
        for plan in report["completed"].values())
    report["host_runtime_verified"] = report["ok"] and not args.k
    report["runtime_verified"] = (report["host_runtime_verified"]
                                  and requested_targets_covered(report["target_coverage"]))


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--qqc", type=Path, help="Stage 0 executable")
    cli.add_argument("--selfhost", type=Path, help="Selfhost executable")
    cli.add_argument("--root", type=Path, default=ROOT, help="source tree containing the matrix fixtures")
    cli.add_argument("--std", type=Path, help="SDK under test (default is the source tree's std directory)")
    cli.add_argument("--out", type=Path, help="new directory for the report")
    cli.add_argument("--inventory", action="store_true", help="resolve profiles without launching either compiler")
    cli.add_argument("-k", action="append", default=[], help="repeat to select a union of case-name substrings")
    cli.add_argument("--jobs", type=int, default=2)
    cli.add_argument("--timeout", type=float, default=45)
    args = cli.parse_args(argv)
    if args.jobs <= 0 or args.timeout <= 0 or not math.isfinite(args.timeout):
        cli.error("jobs and timeout must be positive")
    if not args.inventory and not all((args.qqc, args.selfhost, args.out)):
        cli.error("--qqc, --selfhost and --out are required for execution")
    root = args.root.resolve()
    out = args.out.resolve() if args.out else None
    if out is not None:
        out.mkdir(parents=True)
    report = {"version": 1, "root": str(root), "host": [platform.system(), platform.machine()],
              "ok": False, "runtime_verified": False, "host_runtime_verified": False}
    try:
        all_cases = [case for case in fixture_cases(root) if case.kind == "run"]
        require(len({case.name for case in all_cases}) == len(all_cases), "duplicate runtime case names")
        cases = [case for case in all_cases if not args.k or any(part in case.name for part in args.k)]
        require(bool(cases), "selection contains zero runtime cases")
        plans = [tuple(profiles(case)) for case in cases]
        report.update(selected=len(cases), total=len(all_cases), profiles=counts(plans),
                      target_coverage=target_coverage(plans),
                      manifest_sha256=runtime_manifest(all_cases))
        if args.inventory:
            report["ok"] = True
        else:
            execute(report, args, cases, plans, root, out)
    except (OSError, ValueError) as error:
        report["error"] = str(error)
    if out is not None:
        (out / "report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key not in ("results", "probe")}, sort_keys=True))
    return int(not report["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
