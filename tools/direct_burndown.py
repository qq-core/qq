#!/usr/bin/env python3
"""Run verified direct drivers, flagship programs and the safety matrix. Rank all gaps."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager, nullcontext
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

from direct_host import direct_runner, unique_fields, verified_artifact, wine_drive
import safety_matrix as matrix
if __package__:
    from .direct_apps import APPS, for_target
    from .direct_discovery import declared_tests, has_main
    from . import direct_programs, direct_qemu
else:
    from direct_apps import APPS, for_target
    from direct_discovery import declared_tests, has_main
    import direct_programs, direct_qemu

TARGETS = ("x86_64-linux", "aarch64-linux", "riscv64-linux", "aarch64", "x86_64-windows")
WINDOWS = "x86_64-windows"
MAIN = "selfhost/src/main.qq"
SUITES = ("tests", "std", "apps", "safety", "selfhost")
VERIFY = "error[verify-output]:"
LOADER = re.compile(r"qemu-[\w-]+: Could not open '/[^'\n]*/ld[^'/\n]*': No such file or directory")


def classify(error, default):
    if isinstance(error, (subprocess.TimeoutExpired, TimeoutError)):
        return "timeout"
    detail = str(error)
    if VERIFY in detail:
        reason = (detail.split(VERIFY, 1)[1].strip() or "unspecified").splitlines()[0]
        return "verify-output/" + reason.split(" at offset ")[0]
    if LOADER.search(detail):
        return "missing loader"
    if ("cannot select a Windows DLL for" in detail
            or ("extern" in detail and ("does not support" in detail or "unsupported" in detail))):
        return "extern"
    if "unknown flag" in detail or "unsupported target" in detail:
        return "unsupported CLI"
    trap = re.search(r"(?:qq trap |trap:)(0x[0-9a-fA-F]+)", detail)
    if trap:
        return "trap/" + trap[1]
    codes = sorted(set(matrix.DIAG_RE.findall(detail)))
    if codes:
        return "diagnostic/" + "+".join(codes)
    return "timeout" if "timed out" in detail.lower() else default


def excerpt(text, half=400):
    return text if len(text) <= 2 * half else text[:half - 5] + "\n...\n" + text[-half:]


class Report:
    def __init__(self, compiler, sdk, targets, release=True, drive=None):
        self.compiler = str(compiler)
        self.sdk = sdk
        self.targets = targets
        self.release = release
        self.drive = drive
        self.driver_dir = None
        self.flags = ("--release",) if release else ()
        self.driver_hashes = {}
        self.build_only = {}
        self.blocked = {}
        self.counts = {}
        self.gaps = []

    def record(self, target, suite, name, failure="", detail=""):
        key = f"{target}/{suite}"
        counts = self.counts.setdefault(key, {"total": 0, "passed": 0})
        counts["total"] += 1
        if failure:
            self.gaps.append(dict(target=target, suite=suite, name=name, cluster=failure, detail=excerpt(detail)))
        else:
            counts["passed"] += 1

    def block(self, target, suite, name, reason):
        # One missing runner or failed build is one root gap. Keep every dependent
        # execution visible without counting it as another build failure.
        self.blocked.setdefault(f"{target}/{suite}", []).append(dict(name=name, reason=reason))

    def result(self):
        grouped = Counter(g["cluster"] for g in self.gaps)
        ranked = dict(sorted(grouped.items(), key=lambda kv: (-kv[1], kv[0])))
        return dict(compiler=self.compiler, std=str(self.sdk), runners=self.targets, test_compilers=self.driver_hashes,
                    release=self.release, counts=self.counts, build_only=self.build_only, blocked=self.blocked,
                    clusters=ranked, gaps=self.gaps)


def parse_tests(p, path, target, release):
    """A missing row or contradictory process status must not turn into a passing file."""
    data = json.loads(p.stdout, object_pairs_hook=unique_fields)
    if not isinstance(data, dict):
        raise ValueError("expected a test report")
    drivers = data.get("verified_drivers")
    if (data.get("target") != target or data.get("release") is not release
            or type(drivers) is not int or drivers not in (0, 1)
            or data.get("backend_verified", False) is not bool(drivers)):
        raise ValueError("missing or inconsistent test driver verification")
    # Child output shares the compiler's stderr and can contain example diagnostics.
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
    # A single file can produce a failed build, an empty selection or one verified driver.
    if (drivers and not cases) or (not drivers and (passed or skipped)):
        raise ValueError("verified driver count contradicts test results")
    return cases, bool(drivers)


def case_failure(detail, verified):
    # A running program's final trap takes precedence over earlier printed examples.
    last = verified and re.search(r"qq trap (0x[0-9a-fA-F]+)(?: \([^\n)]*\)(?: at [^\n]*)?)?\s*\Z", detail)
    return "trap/" + last[1] if last else classify(detail, "test failure" if verified else "build")


def isolate(cmd, child, cwd, path, name, cluster, detail, target, release, verified):
    def together(kind, outcome):
        # A failed build ran no tests. An isolated result cannot replace that evidence.
        failure = kind if verified and kind else "shared driver/" + cluster
        return failure, f"{excerpt(detail, 190)}\nIn isolation: {excerpt(outcome, 190)}"

    try:
        p = subprocess.run([*cmd, "-k", name], env=child, cwd=cwd, capture_output=True, timeout=120)
        if p.returncode and not p.stdout.strip():
            error = p.stderr.decode(errors="replace").strip()
            return together(classify(error, "isolation failed"), f"exit {p.returncode}: {error}")
        rows, built = parse_tests(p, path, target, release)
    except (subprocess.TimeoutExpired, TimeoutError) as e:
        return together("isolation timeout", str(e))
    except (OSError, KeyError, TypeError, ValueError) as e:
        return together("isolation failed", f"Invalid report: {e}")
    # -k is a substring filter. Do not assign a sibling's first trap to this case.
    if len(rows) != 1 or rows[0]["name"] != name:
        return together("ambiguous test output", "Filter did not select just this case")
    if rows[0]["ok"]:
        return together("", "passed")
    if rows[0].get("skipped"):
        return together("skipped in isolation", "Skipped")
    reason = rows[0].get("detail") or p.stderr.decode(errors="replace").strip()
    if not reason or (not verified and (built or reason != detail)):
        return together("test failure", reason or "Failed without a diagnostic")
    return case_failure(reason, built), reason


def run_tests(report, target, suite, paths, child, *, wine_driver=None, cwd=ROOT):
    driver = [*report.targets[target], wine_driver] if wine_driver else [report.compiler]
    for source in paths:
        try:
            label = Path(os.path.relpath(source, ROOT)).as_posix()
        except ValueError:  # The standard library may be on another Windows volume.
            label = source.as_posix()
        path = "Z:" + str(source) if wine_driver else label
        expected = declared_tests(source)
        if report.targets[target] is None or (target == WINDOWS and report.drive and not wine_driver):
            reason = "missing runner" if report.targets[target] is None else "test compiler build failed"
            for name in expected.elements():
                report.block(target, suite, label + " / " + name, reason)
            continue
        cmd = [*driver, "test", "-t", target, *report.flags, "--no-cache", "--verify-output", "--json", path]
        try:
            p = subprocess.run(cmd, env=child, cwd=cwd, capture_output=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as e:
            driver_error(report, target, suite, label, expected, str(e), classify(e, "driver"))
            continue
        stderr = p.stderr.decode(errors="replace").strip()
        try:
            cases, verified = parse_tests(p, path, target, report.release)
            actual = Counter(case["name"] for case in cases)
            extra = actual - expected
            if extra:
                raise ValueError(f"unexpected or duplicate test results: {dict(extra)}")
        except (KeyError, TypeError, ValueError) as e:
            detail = f"exit {p.returncode}, {e}\n{stderr}"
            error = stderr if p.returncode and not p.stdout.strip() else ""
            cluster = classify(error, "invalid test report")
            driver_error(report, target, suite, label, expected, detail, cluster)
            continue
        for missing in (expected - actual).elements():
            report.record(target, suite, label + " / " + missing, "incomplete test report", stderr)
        for case in cases:
            name = label + " / " + case["name"]
            if case.get("skipped"):
                report.record(target, suite, name, "skipped", stderr)
            elif not case["ok"]:
                detail = case.get("detail") or stderr
                cluster = case_failure(detail, verified)
                # A file can contain several distinct traps. Replay when it has no per-case detail.
                if len(cases) > 1 and not case.get("detail") and stderr:
                    cluster, detail = isolate(cmd, child, cwd, path, case["name"], cluster, detail,
                                              target, report.release, verified)
                report.record(target, suite, name, cluster, detail)
            else:
                report.record(target, suite, name)


def driver_error(report, target, suite, label, expected, detail, cluster):
    for name in expected.elements() if expected else [""]:
        report.record(target, suite, label + (" / " + name if name else ""), cluster, detail)


def build(report, target, suite, source, folder, child):
    binary = folder / ("app.exe" if target == "x86_64-windows" else "app")
    cmd = [report.compiler, "build", "-t", target, "--verify-output", *report.flags, "--receipt", "-",
           "-o", binary, source]
    try:
        p = subprocess.run(cmd, cwd=ROOT, env=child, capture_output=True, timeout=180)
        if p.returncode or VERIFY.encode() in p.stderr:
            raise ValueError(f"exit {p.returncode}\n{p.stderr.decode(errors='replace')}")
        verified_artifact(p.stdout, binary, target, report.release)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
        report.record(target, suite, source, classify(e, "build"), str(e))
        return None
    report.record(target, suite, source)
    return binary


@contextmanager
def runtime_temp(drive, folder):
    if not drive:
        yield
        return
    # Independently launched PE programs inherit POSIX TMPDIR verbatim from Wine.
    saved = os.environ.get("TMPDIR")
    os.environ["TMPDIR"] = "C:/" + folder.name
    try:
        yield
    finally:
        if saved is None:
            del os.environ["TMPDIR"]
        else:
            os.environ["TMPDIR"] = saved


def run_binary(report, target, family, source, oracle, child):
    drive = report.drive if target == WINDOWS else None
    with tempfile.TemporaryDirectory(dir=drive) as work:
        folder = Path(work)
        binary = build(report, target, family + " builds", source, folder, child)
        runner = report.targets[target]
        if oracle is None:
            return
        if binary is None or runner is None:
            report.block(target, family + " runs", source, "build failed" if binary is None else "missing runner")
            return
        try:
            with runtime_temp(drive, folder):
                oracle([*runner, binary], folder)
        except (AssertionError, HTTPException, OSError, KeyError, TypeError, ValueError, RuntimeError,
                subprocess.SubprocessError, zlib.error) as e:
            cluster = classify(e, "output/" + Path(source).stem)
            report.record(target, family + " runs", source, cluster, repr(e))
        else:
            report.record(target, family + " runs", source)


def run_programs(report, target, paths, child):
    for path in paths:
        source = path.relative_to(ROOT).as_posix()
        try:
            if not has_main(report.compiler, path, child):
                continue
        except (OSError, subprocess.TimeoutExpired, KeyError, TypeError, ValueError) as e:
            report.record(target, "entry discovery", source, classify(e, "sigs"), str(e))
            continue
        if direct_programs.runnable(path, target):
            run_binary(report, target, "test program", source, partial(direct_programs.exercise, path, target), child)
        else:
            report.build_only.setdefault(target, []).append(source)
            run_binary(report, target, "other platform", source, None, child)


def profiles(case):
    # Preserve development-only invariants and explicit unchecked controls. Both
    # original native backends may request the same mode, so count it once.
    if case.kind == "check":
        return (), [("check", case)]
    if case.kind != "run" or not case.profiles:
        raise ValueError(f"{case.name} has no runtime profile")
    modes, controls = {}, []
    for name, flags in case.profiles:
        if name == "interp":
            if flags[:2] != ("-t", "interp"):
                raise ValueError(f"{case.name} has an unrecognized interpreter profile {flags!r}")
            controls.append((name, replace(case, profiles=((name, flags),))))
        elif flags[:2] in (("-t", "native"), ("-t", "aarch64")):
            modes[flags[2:]] = None
        else:
            raise ValueError(f"{case.name} has an unrecognized direct profile {flags!r}")
    return modes, controls


def evaluate(report, case, tag, work, child, runner=None):
    try:
        return matrix.run_case(report.compiler, tag, case, work, child, False, runner_override=runner)
    except (subprocess.TimeoutExpired, TimeoutError) as e:
        return matrix.RunResult(False, "TIMEOUT", str(e))
    except (OSError, UnicodeError, subprocess.SubprocessError) as e:
        return matrix.RunResult(False, "matrix execution", str(e))


def matrix_failure(result, *, direct=False):
    # Each run uses a single profile. Its status identifies the failing phase
    # even when a running program prints examples of compiler diagnostics.
    if result.ok:
        return ""
    phase = result.summary.partition(":")[2]
    if result.summary in ("TIMEOUT", "no-wl:TIMEOUT") or phase in ("b-timeout", "r-timeout"):
        return "timeout"
    if phase == "receipt":
        return "invalid build receipt"
    if phase.startswith("build("):
        return classify(result.detail, "build")
    trap = re.fullmatch(r"(?:trap:|got )(0x[0-9a-f]+)", phase)
    if trap:
        return "trap/" + trap[1]
    if phase == "exit0":
        return "safety runtime"
    if direct and phase:
        return "missing loader" if LOADER.search(result.detail) else "safety runtime"
    return classify(result.detail, result.summary)


def run_matrix(report, cases, child, work):
    for case in cases:
        modes, controls = profiles(case)
        for idx, (kind, control) in enumerate(controls):
            result = evaluate(report, control, f"{kind}-{idx}", work, child)
            report.record(kind, "safety", case.name, matrix_failure(result), result.summary + "\n" + result.detail)
        for target, runner in report.targets.items():
            for idx, flags in enumerate(modes):
                mode = " ".join(flags) or "dev"
                suite = "safety extern" if case.requires_extern else "safety"
                if runner is None:
                    report.block(target, suite, case.name + " / " + mode, "missing runner")
                    continue
                profile = (target, ("-t", target, "--verify-output", *flags))
                explicit = replace(case, profiles=(profile,))
                result = evaluate(report, explicit, f"{target}-{idx}", work, child, runner)
                detail = result.summary + "\n" + result.detail
                failure = matrix_failure(result, direct=True)
                report.record(target, suite, case.name + " / " + mode, failure, detail)


def analyze(args):
    targets = {name: direct_runner(name, ROOT, test_driver=True) for name in args.target or TARGETS}
    if args.wine:
        if WINDOWS not in targets or os.name == "nt":
            raise ValueError("--wine is for the x86_64-windows target on a non-Windows host")
        targets[WINDOWS] = (str(args.wine),)
    if not args.target:
        targets = {name: runner for name, runner in targets.items() if runner is not None}
    if not targets:
        raise ValueError("no runnable direct target")
    digest = hashlib.sha256(args.bin.read_bytes()).hexdigest()
    report = Report(args.bin, args.std, targets, release=not args.dev)
    failure = partial(report.record, WINDOWS, "execution", "Wine helper", "wine helper")
    roots = direct_qemu.sysroots(targets, getattr(args, "qemu_sysroot", ()))
    with direct_qemu.drivers(targets, roots) as (report.targets, report.driver_dir):
        with wine_drive(args.wine, failure) if args.wine else nullcontext() as drive:
            report.drive = drive
            sweep(args, report)
    report.targets = targets
    if digest != hashlib.sha256(args.bin.read_bytes()).hexdigest():
        raise ValueError("compiler changed during the run")
    return dict(compiler_sha256=digest, qemu_sysroots=roots, **report.result())


def sweep(args, report):
    drive = report.drive
    suites = args.suite or SUITES
    child = dict(os.environ, QQ_STD=str(args.std))
    if report.driver_dir:
        child["PATH"] = os.pathsep.join((report.driver_dir, child.get("PATH", os.defpath)))

    def selected(name):
        return not args.filter or any(term in name for term in args.filter)

    for target, runner in report.targets.items():
        if runner is None and any(suite != "selfhost" for suite in suites):
            report.record(target, "execution", target, "missing runner")
        selfhost = "selfhost" in suites and selected(MAIN)
        groups = {}
        for group, root in (("tests", ROOT / "tests"), ("std", args.std)):
            if group in suites:
                groups[group] = [p for p in sorted(root.rglob("*.qq")) if selected(p.relative_to(root).as_posix())]
                if not groups[group] and not args.filter:
                    raise ValueError(f"no sources in {root}")
        # The Windows test driver launches PE children through CreateProcess.
        # Keep the verified PE compiler and its working directory on Wine's C: drive.
        hosted = target == WINDOWS and drive and any(groups.values())
        with tempfile.TemporaryDirectory(dir=drive) if hosted else nullcontext(ROOT) as work:
            cwd = Path(work)
            driver, settings = None, child
            if hosted:
                driver = build(report, target, "selfhost" if selfhost else "test compiler", MAIN, cwd, child)
                selfhost = False
                if driver:
                    report.driver_hashes[target] = hashlib.sha256(driver.read_bytes()).hexdigest()
                    tmp = "C:/" + cwd.name
                    settings = dict(child, QQ_STD="Z:" + str(args.std), TMP=tmp, TEMP=tmp, TMPDIR=tmp)
            for group, paths in groups.items():
                run_tests(report, target, group, paths, settings, wine_driver=driver, cwd=cwd)
                if group == "tests":
                    run_programs(report, target, paths, child)
        if "apps" in suites:
            for name in APPS:
                if selected(name):
                    file, oracle = for_target(name, target)
                    run_binary(report, target, "app", f"bench/apps/{name}/{file}", oracle, child)
        if selfhost:
            with tempfile.TemporaryDirectory() as work:
                build(report, target, "selfhost", MAIN, Path(work), child)
    if "safety" in suites:
        cases = [c for c in matrix.build_cases() if selected(c.name)]
        if len({c.name for c in cases}) != len(cases):
            raise ValueError("duplicate safety case name")
        with tempfile.TemporaryDirectory() as work:
            run_matrix(report, cases, child, work)
    if not report.blocked and not any(not key.endswith(("/test compiler", "/execution")) for key in report.counts):
        raise ValueError("no matching cases")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", "--qq", type=Path, default=ROOT / "bin" / ("qq.exe" if os.name == "nt" else "qq"))
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--qemu-sysroot", action="append", default=[], metavar="TARGET=DIR",
                        help="set the loader prefix for dynamic Linux images (default /usr/TARGET-gnu when installed)")
    parser.add_argument("--wine", type=Path,
                        help="run x86_64-windows via this Wine binary in an initialized WINEPREFIX")
    parser.add_argument("-t", "--target", action="append", choices=TARGETS,
                        type=lambda t: "aarch64" if t == "aarch64-darwin" else t,
                        help="repeat to select targets. aarch64-darwin is aarch64. Defaults to runnable targets")
    parser.add_argument("--suite", action="append", choices=SUITES)
    parser.add_argument("-k", "--filter", action="append", help="select source paths, app names or safety case names")
    parser.add_argument("--dev", action="store_true",
                        help="build and test in development mode. Safety cases keep their declared profiles.")
    parser.add_argument("--json", action="store_true", help="include every gap and its diagnostic")
    args = parser.parse_args()
    args.bin, args.std = args.bin.resolve(), args.std.resolve()
    if args.wine:
        args.wine = args.wine.absolute()
        os.environ.setdefault("WINEDEBUG", "-all")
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
        for target, prefix in result["qemu_sysroots"].items():
            print(target, "dynamic QEMU prefix", prefix)
        for key, row in result["counts"].items():
            print(f"{key:32} {row['passed']:5}/{row['total']}")
        for key, rows in result["blocked"].items():
            print(f"{key:32} {len(rows):5} blocked", dict(Counter(row["reason"] for row in rows)))
        for cluster, count in result["clusters"].items():
            print(f"{count:5} {cluster}")
            for gap in result["gaps"]:
                if gap["cluster"] == cluster:
                    print("      ", gap["target"], gap["name"])
    return int(bool(result["gaps"]))


if __name__ == "__main__":
    sys.exit(main())
