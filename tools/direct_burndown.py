#!/usr/bin/env python3
"""Run verified direct drivers, flagship programs and the safety matrix. Rank all gaps."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import replace
from functools import partial
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))

from direct_host import direct_runner
import safety_matrix as matrix
if __package__:
    from .direct_apps import APPS
    from . import direct_programs
else:
    from direct_apps import APPS
    import direct_programs

TARGETS = ("x86_64-linux", "aarch64-linux", "riscv64-linux", "aarch64", "x86_64-windows")
SUITES = ("tests", "std", "apps", "safety", "selfhost")
VERIFY = "error[verify-output]:"


def classify(detail, default):
    if VERIFY in detail:
        reason = (detail.split(VERIFY, 1)[1].strip() or "unspecified").splitlines()[0]
        return "verify-output/" + reason.split(" at offset ")[0]
    if "extern" in detail and ("does not support" in detail or "unsupported" in detail):
        return "extern"
    if "unknown flag" in detail or "unsupported target" in detail:
        return "unsupported CLI"
    if "timeout" in detail.lower() or "timed out" in detail.lower():
        return "timeout"
    trap = re.search(r"(?:qq trap |trap:)(0x[0-9a-fA-F]+)", detail)
    if trap:
        return "trap/" + trap[1]
    codes = sorted(set(matrix.DIAG_RE.findall(detail)))
    return "diagnostic/" + "+".join(codes) if codes else default


class Report:
    def __init__(self, compiler, sdk, targets, release=True):
        self.compiler = str(compiler)
        self.sdk = sdk
        self.targets = targets
        self.release = release
        self.flags = ("--release",) if release else ()
        self.counts = {}
        self.gaps = []

    def record(self, target, suite, name, failure="", detail=""):
        key = f"{target}/{suite}"
        counts = self.counts.setdefault(key, {"total": 0, "passed": 0})
        counts["total"] += 1
        if failure:
            self.gaps.append(dict(target=target, suite=suite, name=name, cluster=failure, detail=detail[:800]))
        else:
            counts["passed"] += 1

    def result(self):
        grouped = Counter(g["cluster"] for g in self.gaps)
        ranked = dict(sorted(grouped.items(), key=lambda kv: (-kv[1], kv[0])))
        return dict(compiler=self.compiler, std=str(self.sdk), runners=self.targets,
                    release=self.release, counts=self.counts,
                    clusters=ranked, gaps=self.gaps)


def parse_tests(p, path):
    """A missing row or contradictory process status must not turn into a passing file."""
    data = json.loads(p.stdout)
    if not isinstance(data, dict):
        raise ValueError("expected a test report")
    cases = data.get("cases", [])
    if not isinstance(cases, list) or not all(
            isinstance(row, dict) and row.get("file") == path and isinstance(row.get("name"), str)
            and isinstance(row.get("ok"), bool) and not (row["ok"] and row.get("skipped"))
            and isinstance(row.get("skipped", False), bool) and isinstance(row.get("detail", ""), str)
            for row in cases):
        raise ValueError("malformed test case")
    if any(type(data.get(key, 0)) is not int for key in ("total", "passed", "failed", "skipped")):
        raise ValueError("malformed counts")
    passed = sum(row["ok"] and not row.get("skipped") for row in cases)
    skipped = sum(bool(row.get("skipped")) for row in cases)
    failed = len(cases) - passed - skipped
    if (data["total"], data["passed"], data["failed"], data.get("skipped", 0), p.returncode) != (
            len(cases), passed, failed, skipped, int(bool(failed))):
        raise ValueError("inconsistent test counts or exit status")
    return cases


def isolate(cmd, child, path, name, cluster, detail):
    # One unsupported call prevents every test in the same driver from running.
    # Keep the original failure in the totals even if the test passes alone.
    try:
        p = subprocess.run([*cmd, "-k", name], env=child, cwd=ROOT, capture_output=True, timeout=120)
        rows = parse_tests(p, path)
    except (OSError, subprocess.TimeoutExpired, KeyError, TypeError, ValueError) as e:
        return cluster, f"{detail}\nIsolated run failed to report results: {e}"
    if len(rows) == 1 and rows[0]["name"] == name:
        if rows[0]["ok"]:
            return "shared driver/" + cluster, f"{detail}\nPasses in isolation"
        if rows[0].get("skipped"):
            return cluster, f"{detail}\nSkipped in isolation"
        reason = p.stderr.decode(errors="replace").strip() or rows[0].get("detail", "")
        if reason != detail:
            return cluster, f"{detail}\nIsolated failure: {reason}"
    return cluster, detail


def run_tests(report, target, suite, paths, child):
    for source in paths:
        path = os.path.relpath(source, ROOT)
        cmd = [report.compiler, "test", "-t", target, *report.flags, "--no-cache", "--verify-output", "--json", path]
        try:
            p = subprocess.run(cmd, env=child, cwd=ROOT, capture_output=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as e:
            report.record(target, suite, path, classify(str(e), "driver"), str(e))
            continue
        stderr = p.stderr.decode(errors="replace").strip()
        try:
            cases = parse_tests(p, path)
        except (KeyError, TypeError, ValueError) as e:
            detail = f"exit {p.returncode}, {e}\n{stderr}"
            report.record(target, suite, path, classify(detail, "invalid test report"), detail)
            continue
        declared = len(re.findall(r'^test\s+"', source.read_text(encoding="utf-8"), re.MULTILINE))
        if len(cases) < declared:
            detail = f"found {declared} test declarations but only {len(cases)} results"
            report.record(target, suite, path, "incomplete test report", detail)
        for case in cases:
            name = path + " / " + case["name"]
            if case.get("skipped"):
                report.record(target, suite, name, "skipped", stderr)
            elif not case["ok"]:
                detail = case.get("detail") or stderr
                cluster = classify(detail, "test failure")
                if len(cases) > 1 and (cluster == "extern" or cluster.startswith("verify-output/")):
                    cluster, detail = isolate(cmd, child, path, case["name"], cluster, detail)
                report.record(target, suite, name, cluster, detail)
            else:
                report.record(target, suite, name)


def build(report, target, suite, source, folder, child):
    binary = folder / ("app.exe" if target == "x86_64-windows" else "app")
    cmd = [report.compiler, "build", "-t", target, "--verify-output", *report.flags, "--receipt", "-",
           "-o", binary, source]
    try:
        p = subprocess.run(cmd, cwd=ROOT, env=child, capture_output=True, timeout=180)
        if p.returncode:
            raise ValueError(f"exit {p.returncode}\n{p.stderr.decode(errors='replace')}")
        receipt = json.loads(p.stdout)
        if (not isinstance(receipt, dict) or receipt.get("target") != target
                or receipt.get("backend_verified") is not True or receipt.get("release") is not report.release
                or binary.stat().st_size == 0 or receipt.get("artifact_bytes") != binary.stat().st_size
                or receipt.get("artifact_sha256") != hashlib.sha256(binary.read_bytes()).hexdigest()):
            raise ValueError("receipt does not match the requested build or artifact")
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
        report.record(target, suite, source, classify(str(e), "build"), str(e))
        return None
    report.record(target, suite, source)
    return binary


def run_binary(report, target, family, source, oracle, child):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        binary = build(report, target, family + " builds", source, folder, child)
        runner = report.targets[target]
        if binary is None or runner is None or oracle is None:
            return
        try:
            oracle([*runner, binary], folder)
        except (AssertionError, HTTPException, OSError, ValueError, RuntimeError,
                subprocess.SubprocessError, zlib.error) as e:
            cluster = classify(str(e), "output/" + Path(source).stem)
            report.record(target, family + " runs", source, cluster, repr(e))
        else:
            report.record(target, family + " runs", source)


def run_programs(report, target, paths, child):
    for path in paths:
        if not re.search(r"^main\s*\(", path.read_text(encoding="utf-8"), re.MULTILINE):
            continue
        source = str(path.relative_to(ROOT))
        if direct_programs.runnable(path, target):
            run_binary(report, target, "test program", source, partial(direct_programs.exercise, path), child)
        else:
            run_binary(report, target, "other platform", source, None, child)


def profiles(case):
    # Preserve development-only invariants and explicit unchecked controls. Both
    # original native backends may request the same mode, so count it once.
    if case.kind != "run" or not case.profiles:
        raise ValueError(f"{case.name} has no runtime profile")
    modes = {}
    for name, flags in case.profiles:
        if name == "interp":
            if flags[:2] != ("-t", "interp"):
                raise ValueError(f"{case.name} has an unrecognized interpreter profile {flags!r}")
        else:
            if flags[:2] not in (("-t", "native"), ("-t", "aarch64")):
                raise ValueError(f"{case.name} has an unrecognized direct profile {flags!r}")
            modes[flags[2:]] = None
    return list(modes)


def evaluate(report, case, tag, work, child, runner=None):
    try:
        return matrix.run_case(report.compiler, tag, case, work, child, False, runner_override=runner)
    except (OSError, UnicodeError, subprocess.SubprocessError) as e:
        return matrix.RunResult(False, "matrix execution", str(e))


def run_matrix(report, cases, child, work):
    for case in cases:
        modes = [] if case.kind == "check" else profiles(case)
        if not modes:
            kind = "check" if case.kind == "check" else "interp"
            result = evaluate(report, case, kind, work, child)
            cluster = "" if result.ok else classify(result.detail, result.summary)
            report.record(kind, "safety", case.name, cluster, result.summary + "\n" + result.detail)
            continue
        for target, runner in report.targets.items():
            if runner is None:
                continue
            for idx, flags in enumerate(modes):
                mode = " ".join(flags) or "dev"
                profile = (target, ("-t", target, "--verify-output", *flags))
                explicit = replace(case, profiles=(profile,))
                result = evaluate(report, explicit, f"{target}-{idx}", work, child, runner)
                detail = result.summary + "\n" + result.detail
                failure = "" if result.ok else classify(detail, "safety runtime")
                suite = "safety extern" if case.requires_extern else "safety"
                report.record(target, suite, case.name + " / " + mode, failure, detail)


def analyze(args):
    targets = {name: direct_runner(name, ROOT, test_driver=True) for name in args.target or TARGETS}
    if not args.target:
        targets = {name: runner for name, runner in targets.items() if runner is not None}
    if not targets:
        raise ValueError("no runnable direct target")
    digest = hashlib.sha256(args.bin.read_bytes()).hexdigest()
    report = Report(args.bin, args.std, targets, release=not args.dev)
    suites = args.suite or SUITES
    child = dict(os.environ, QQ_STD=str(args.std))

    def selected(name):
        return not args.filter or any(term in name for term in args.filter)

    for target, runner in targets.items():
        if runner is None and any(suite != "selfhost" for suite in suites):
            report.record(target, "execution", target, "missing runner")
        for group, root in (("tests", ROOT / "tests"), ("std", args.std)):
            if group not in suites:
                continue
            paths = [p for p in sorted(root.rglob("*.qq")) if selected(str(p.relative_to(root)))]
            if not paths and not args.filter:
                raise ValueError(f"no sources in {root}")
            if runner is not None:
                run_tests(report, target, group, paths, child)
            if group == "tests":
                run_programs(report, target, paths, child)
        if "apps" in suites:
            for name, (file, oracle) in APPS.items():
                if selected(name):
                    run_binary(report, target, "app", f"bench/apps/{name}/{file}", oracle, child)
        if "selfhost" in suites and selected("selfhost/src/main.qq"):
            with tempfile.TemporaryDirectory() as work:
                build(report, target, "selfhost", "selfhost/src/main.qq", Path(work), child)
    if "safety" in suites:
        cases = [c for c in matrix.build_cases() if selected(c.name)]
        if len({c.name for c in cases}) != len(cases):
            raise ValueError("duplicate safety case name")
        with tempfile.TemporaryDirectory() as work:
            run_matrix(report, cases, child, work)
    if not report.counts:
        raise ValueError("no matching cases")
    if digest != hashlib.sha256(args.bin.read_bytes()).hexdigest():
        raise ValueError("compiler changed during the run")
    return dict(compiler_sha256=digest, **report.result())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", "--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("-t", "--target", action="append", choices=TARGETS,
                        help="repeat to select targets, default is all runnable native and emulated targets")
    parser.add_argument("--suite", action="append", choices=SUITES)
    parser.add_argument("-k", "--filter", action="append", help="select source paths, app names or safety case names")
    parser.add_argument("--dev", action="store_true",
                        help="build and test in development mode. Safety cases keep their declared profiles.")
    parser.add_argument("--json", action="store_true", help="include every gap and its diagnostic")
    args = parser.parse_args()
    args.bin, args.std = args.bin.resolve(), args.std.resolve()
    if not args.bin.is_file() or not os.access(args.bin, os.X_OK) or not args.std.is_dir():
        parser.error("supply a compiler with --bin and the standard library with --std")
    try:
        result = analyze(args)
    except ValueError as e:
        parser.error(str(e))
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print("compiler", result["compiler_sha256"], "dev" if args.dev else "release")
        for name, runner in result["runners"].items():
            print(name, "unavailable" if runner is None else " ".join(runner) or "native")
        for key, row in result["counts"].items():
            print(f"{key:32} {row['passed']:5}/{row['total']}")
        for cluster, count in result["clusters"].items():
            print(f"{count:5} {cluster}")
            for gap in result["gaps"]:
                if gap["cluster"] == cluster:
                    print("      ", gap["target"], gap["name"])
    return int(bool(result["gaps"]))


if __name__ == "__main__":
    sys.exit(main())
