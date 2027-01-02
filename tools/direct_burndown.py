#!/usr/bin/env python3
"""Run verified direct drivers, flagship programs and the safety matrix. Rank all gaps."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from functools import cache, partial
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

from direct_host import MissingDependency, direct_runner, verified_artifact, wine_drive
import safety_matrix as matrix
from safety_matrix_eval import runtime_env, runtime_stderr
if __package__:
    from .direct_apps import APPS, for_target
    from .direct_discovery import Filters, declared_tests, has_main, inventory, isolation_filter
    from .direct_report import Report, excerpt, failed_phase, parse_tests, print_gaps
    from .direct_report import runtime_diagnostic, runtime_failure
    from . import direct_programs, direct_qemu
else:
    from direct_apps import APPS, for_target
    from direct_discovery import Filters, declared_tests, has_main, inventory, isolation_filter
    from direct_report import Report, excerpt, failed_phase, parse_tests, print_gaps
    from direct_report import runtime_diagnostic, runtime_failure
    import direct_programs, direct_qemu

TARGETS = ("x86_64-linux", "aarch64-linux", "riscv64-linux", "aarch64", "x86_64-windows")
WINDOWS = "x86_64-windows"
MAIN = "selfhost/src/main.qq"
SUITES = ("tests", "std", "apps", "safety", "selfhost", "compiler-tests")
VERIFY = "error[verify-output]:"


def classify(error, default):
    if isinstance(error, (subprocess.TimeoutExpired, TimeoutError)):
        return "timeout"
    detail = str(error)
    if VERIFY in detail:
        reason = (detail.split(VERIFY, 1)[1].strip() or "unspecified").splitlines()[0]
        return "verify-output/" + reason.split(" at offset ")[0]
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


def case_failure(detail, verified, framed, loader):
    if verified and loader:
        return "missing loader"
    return runtime_diagnostic(detail, "test failure", framed=framed) if verified else classify(detail, "build")


def isolate(run_driver, cmd, path, name, needle, cluster, detail, target, report, verified):
    def together(kind, outcome, built=True):
        # A replay can explain a runtime failure only when both drivers ran.
        failure = kind if verified and built and kind else "shared driver/" + cluster
        evidence = f"{excerpt(detail, 190)}\nIn isolation: {excerpt(outcome, 190)}"
        return failure, evidence, kind or "passed"

    try:
        p, raw, framed = run_driver([*cmd, "-k", needle])
        if p.returncode and not p.stdout.strip():
            error = p.stderr.decode(errors="replace").strip()
            return together(classify(error, "isolation failed"), f"exit {p.returncode}: {error}", built=False)
        rows, built, _, loader = report.driver_results(p, path, target, raw)
    except (subprocess.TimeoutExpired, TimeoutError) as e:
        return together("isolation timeout", str(e))
    except (OSError, KeyError, TypeError, ValueError) as e:
        return together("isolation failed", f"Invalid report: {e}")
    if phase := failed_phase(rows, built):
        reason = rows[0].get("detail") or raw.strip()
        return together(classify(reason, phase), reason or phase, built=False)
    # -k is a substring filter. Do not assign a sibling's first trap to this case.
    if len(rows) != 1 or rows[0]["name"] != name:
        return together("ambiguous test output", "Filter did not select just this case")
    if rows[0]["ok"]:
        return together("", "passed")
    if rows[0].get("skipped"):
        return together("skipped in isolation", "Skipped")
    raw = rows[0].get("detail") or raw
    reason = loader or rows[0].get("detail") or raw.strip()
    kind = case_failure(raw, built, framed, loader) if reason else "test failure"
    if not reason or verified != built or (not verified and reason != detail):
        return together(kind, reason or "Failed without a diagnostic", built)
    return kind, reason, kind


def run_tests(report, target, suite, paths, child, *, wine_driver=None, cwd=ROOT):
    def run_driver(cmd):
        # --no-cache covers the driver. Compiler tests exercise cache publication
        # themselves and need an empty private directory on every replay.
        with artifact_directory() if suite == "compiler-tests" else nullcontext() as cache:
            settings = runtime_env(child, driver=True)
            if cache:
                settings["QQ_CACHE_DIR"] = "Z:" + cache if wine_driver else cache
            p = subprocess.run(cmd, env=settings, cwd=cwd, capture_output=True, timeout=120)
            return p, *runtime_stderr(p.stderr)

    entries = {}
    driver = [*report.targets[target], wine_driver] if wine_driver else [report.compiler]
    for source in paths:
        try:
            label = Path(os.path.relpath(source, ROOT)).as_posix()
        except ValueError:  # The standard library may be on another Windows volume.
            label = source.as_posix()
        path = "Z:" + str(source) if wine_driver else label
        titles = []
        expected = declared_tests(source, titles=titles)
        if report.targets[target] is None or (target == WINDOWS and report.drive and not wine_driver):
            reason = "missing runner" if report.targets[target] is None else "test compiler build failed"
            for name in expected.elements():
                report.block(target, suite, label + " / " + name, reason)
            continue
        cmd = [*driver, "test", "-t", target, *report.flags, "--no-cache", "--verify-output", "--json", path]
        try:
            p, raw, framed = run_driver(cmd)
        except (OSError, subprocess.TimeoutExpired) as e:
            report.driver_error(target, suite, label, expected, str(e), classify(e, "driver"))
            continue
        stderr = raw.strip()
        try:
            cases, verified, entry, loader = report.driver_results(p, path, target, raw)
            # A phase failure before case selection affects every declared test.
            if phase := failed_phase(cases, verified):
                detail = cases[0].get("detail") or stderr
                report.driver_error(target, suite, label, expected, detail, classify(detail, phase))
                continue
            # Each match consumes a declaration. Missing cases and repeated titles are allowed.
            remaining = (name for name, _ in titles)
            for case in cases:
                if case["name"] not in remaining:
                    raise ValueError(f"unexpected or out-of-order test result: {case['name']!r}")
        except (OSError, KeyError, TypeError, ValueError) as e:
            detail = f"exit {p.returncode}, {e}\n{stderr}"
            error = stderr if p.returncode and not p.stdout.strip() else ""
            cluster = classify(error, "driver" if isinstance(e, OSError) else "invalid test report")
            report.driver_error(target, suite, label, expected, detail, cluster)
            continue
        if len(cases) != len(titles):
            missing = expected - Counter(case["name"] for case in cases)
            for name in missing.elements():
                report.record(target, suite, label + " / " + name, "incomplete test report", stderr)
        elif suite == "tests" and not wine_driver and entry is not None and all(c["ok"] for c in cases):
            entries[source] = entry
        for case in cases:
            name = label + " / " + case["name"]
            if case.get("skipped"):
                report.record(target, suite, name, "skipped", stderr)
            elif not case["ok"]:
                detail = loader or case.get("detail") or stderr
                cluster = case_failure(case.get("detail") or raw, verified, framed, loader)
                # Replay cases without individual diagnostics to separate failures in the same driver.
                isolation = None
                if len(cases) > 1 and not case.get("detail") and stderr:
                    needle = isolation_filter(titles, case["name"], os.name == "nt" or bool(wine_driver))
                    if needle is None:
                        cluster = "ambiguous test output" if verified else "shared driver/" + cluster
                    else:
                        cluster, detail, isolation = isolate(run_driver, cmd, path, case["name"], needle,
                                                             cluster, detail, target, report, verified)
                report.record(target, suite, name, cluster, detail, isolation=isolation)
            else:
                report.record(target, suite, name)
    return entries


def build(report, target, suite, source, folder, child):
    binary = folder / ("app.exe" if target == "x86_64-windows" else "app")
    cmd = [report.compiler, "build", "-t", target, "--verify-output", *report.flags, "--receipt", "-",
           "-o", binary, source]
    try:
        p = subprocess.run(cmd, cwd=ROOT, env=runtime_env(child), capture_output=True, timeout=180)
        if p.returncode or VERIFY.encode() in p.stderr:
            raise ValueError(f"exit {p.returncode}\n{p.stderr.decode(errors='replace')}")
        verified_artifact(p.stdout, binary, target, report.release)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
        report.record(target, suite, source, classify(e, "build"), str(e))
        return None
    report.record(target, suite, source)
    return binary, runtime_stderr(p.stderr)[1]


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


def artifact_directory(drive=None):
    return tempfile.TemporaryDirectory(dir=drive or Path(tempfile.gettempdir()).resolve())


def run_binary(report, target, family, source, oracle, child, *, emulated=False):
    runs = family + (" emulations" if emulated else " runs")
    drive = report.drive if target == WINDOWS else None
    with artifact_directory(drive) as work:
        folder = Path(work)
        binary, framed = build(report, target, family + " builds", source, folder, child) or (None, False)
        runner = () if emulated else report.targets[target]
        if oracle is None:
            return
        if binary is None or runner is None:
            report.block(target, runs, source, "build failed" if binary is None else "missing runner")
            return
        try:
            with runtime_temp(drive, folder):
                oracle([*runner, binary], folder)
        except MissingDependency as e:
            report.block(target, runs, source, "missing dependency")
            report.record(target, "execution", e.name, "missing dependency", str(e))
        except (AssertionError, HTTPException, OSError, KeyError, TypeError, ValueError, RuntimeError,
                subprocess.SubprocessError, zlib.error) as e:
            failure = runtime_failure(e, source, framed=framed, target=target, runner=runner)
            report.record(target, runs, source, failure, repr(e))
        else:
            report.record(target, runs, source)


def run_programs(report, target, paths, child, entries=None):
    @cache
    def in_project(directory):
        return any((folder / "qq.toml").is_file() for folder in (directory, *directory.parents))

    for path in paths:
        fixture = path.relative_to(ROOT)
        source = fixture.as_posix()
        try:
            entry = entries.get(path) if entries else None
            # Tests load development dependencies. Programs use the ordinary build graph.
            if entry is None or in_project(path.parent):
                entry = has_main(report.compiler, path, child)
            if not entry:
                continue
        except (OSError, subprocess.TimeoutExpired, KeyError, TypeError, ValueError, RuntimeError) as e:
            report.record(target, "entry discovery", source, classify(e, "entry discovery"), str(e))
            continue
        if direct_programs.runnable(fixture, target):
            oracle = partial(direct_programs.exercise, fixture, target)
            run_binary(report, target, "test program", source, oracle, child,
                       emulated=fixture == direct_programs.DARWIN_UDP)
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
    if phase in ("receipt", "artifact"):
        return "invalid build " + phase
    if phase.startswith("build("):
        return classify(result.detail, "build")
    trap = re.fullmatch(r"(?:trap:|got )(0x[0-9a-f]+)", phase)
    if trap:
        return "trap/" + trap[1]
    if phase == "exit0":
        return "safety runtime"
    if direct and phase == "loader":
        return "missing loader"
    if phase.startswith("trap-exit("):
        return "trap exit status"
    if phase and (direct or result.summary.startswith("interp:")):
        return "safety runtime"
    return classify(result.detail, result.summary)


def run_matrix(report, cases, child, work):
    work = str(Path(work).resolve())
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
    sources = {}
    fingerprint = inventory(ROOT, args.std, sources=sources)
    report = Report(args.bin, args.std, targets, release=not args.dev)
    failure = partial(report.record, WINDOWS, "execution", "Wine helper", "wine helper")
    roots = direct_qemu.sysroots(targets, getattr(args, "qemu_sysroot", ()))
    with direct_qemu.drivers(targets, roots) as (report.targets, report.driver_dir):
        with wine_drive(args.wine, failure) if args.wine else nullcontext() as drive:
            report.drive = drive
            sweep(args, report, sources)
    report.targets = targets
    if digest != hashlib.sha256(args.bin.read_bytes()).hexdigest():
        raise ValueError("compiler changed during the run")
    if fingerprint != inventory(ROOT, args.std):
        raise ValueError("source inventory changed during the run")
    return dict(compiler_sha256=digest, inventory_sha256=fingerprint, qemu_sysroots=roots,
                suites=args.suite or SUITES, filters=args.filter or [], **report.result())


def sweep(args, report, sources):
    drive = report.drive
    suites = args.suite or SUITES
    child = dict(os.environ, QQ_STD=str(args.std))
    if report.driver_dir:
        child["PATH"] = os.pathsep.join((report.driver_dir, child.get("PATH", os.defpath)))

    filters = Filters(ROOT, args.std, args.filter)
    groups = {}
    for group, root in (("tests", ROOT / "tests"), ("std", args.std), ("compiler-tests", ROOT / "selfhost")):
        if group not in suites:
            continue
        key = "selfhost" if group == "compiler-tests" else group
        paths = [p for p in sorted(sources.get(key, ()))
                 if filters.select(p.relative_to(root).as_posix(), p, require_tests=group == "compiler-tests")]
        if not paths and (key not in sources or not args.filter):
            raise ValueError(f"no sources in {root}")
        groups[group] = paths

    compiler = "selfhost" in suites and filters.select(MAIN, ROOT / MAIN)
    apps = []
    if "apps" in suites:
        apps = [name for name, (file, _) in APPS.items() if filters.select(name, ROOT / "bench/apps" / name / file)]
    cases = None
    if "safety" in suites:
        cases = [c for c in matrix.build_cases() if filters.select(c.name)]
        if len({c.name for c in cases}) != len(cases):
            raise ValueError("duplicate safety case name")
    filters.check()

    for target in report.targets:
        selfhost = compiler
        # The Windows test driver launches PE children through CreateProcess.
        # Keep the verified PE compiler and its working directory on Wine's C: drive.
        hosted = target == WINDOWS and drive and any(groups.values())
        with tempfile.TemporaryDirectory(dir=drive) if hosted else nullcontext(ROOT) as work:
            cwd = Path(work)
            driver, settings = None, child
            if hosted:
                suite = "selfhost" if selfhost else "test compiler"
                driver, _ = build(report, target, suite, MAIN, cwd, child) or (None, False)
                selfhost = False
                if driver:
                    report.driver_hashes[target] = hashlib.sha256(driver.read_bytes()).hexdigest()
                    tmp = "C:/" + cwd.name
                    settings = dict(child, QQ_STD="Z:" + str(args.std), TMP=tmp, TEMP=tmp, TMPDIR=tmp)
            for group, paths in groups.items():
                entries = run_tests(report, target, group, paths, settings, wine_driver=driver, cwd=cwd)
                if group == "tests":
                    run_programs(report, target, paths, child, entries)
        for name in apps:
            file, oracle = for_target(name, target)
            run_binary(report, target, "app", f"bench/apps/{name}/{file}", oracle, child)
        if selfhost:
            with artifact_directory() as work:
                build(report, target, "selfhost", MAIN, Path(work), child)
    if cases is not None:
        with artifact_directory() as work:
            run_matrix(report, cases, child, work)
    # An image check or a build for another platform needs no host runner.
    missing = {key.split("/", 1)[0] for key, rows in report.blocked.items()
               if any(row["reason"] == "missing runner" for row in rows)}
    for target in sorted(missing):
        report.record(target, "execution", target, "missing runner")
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
    parser.add_argument("-k", "--filter", action="append",
                        help="match reported .qq paths exactly or search suite-relative paths, "
                             "app names and safety cases. "
                             "Each filter must match at least one selected input")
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
    except (OSError, ValueError) as e:
        parser.error(str(e))
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print("compiler", result["compiler_sha256"], "dev" if args.dev else "release")
        print("source inventory", result["inventory_sha256"])
        for name, runner in result["runners"].items():
            print(name, "unavailable" if runner is None else " ".join(runner) or "native")
        for target, prefix in result["qemu_sysroots"].items():
            print(target, "dynamic QEMU prefix", prefix)
        for key, row in result["counts"].items():
            print(f"{key:32} {row['passed']:5}/{row['total']}")
        for key, rows in result["blocked"].items():
            print(f"{key:32} {len(rows):5} blocked", dict(Counter(row["reason"] for row in rows)))
        print_gaps(result)
    return int(bool(result["gaps"]))


if __name__ == "__main__":
    sys.exit(main())
