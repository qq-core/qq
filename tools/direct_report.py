"""Validate direct test reports and keep ranked failures separate from blocked runs."""
from collections import Counter
import json
from pathlib import Path
import subprocess

from direct_host import OutputMismatch, missing_loader, unique_fields
from mir_driver import json_path
from safety_matrix_eval import _parse_trap


def runtime_diagnostic(stderr, default, *, status=None, framed=False):
    if (trap := _parse_trap(stderr, profile="direct", status=status, framed=framed)) is not None:
        return f"trap/0x{trap:02x}"
    return default


def runtime_failure(error, source, *, framed=False, target=None, runner=()):
    if isinstance(error, (subprocess.TimeoutExpired, TimeoutError)):
        return "timeout"
    default = "output/" + Path(source).stem
    if isinstance(error, OutputMismatch) and error.status:
        if missing_loader(target, runner, error.stderr, status=error.status, has_stdout=error.has_stdout):
            return "missing loader"
        return runtime_diagnostic(error.stderr, default, status=error.status, framed=framed)
    return default


def excerpt(text, half=400):
    return text if len(text) <= 2 * half else text[:half - 5] + "\n...\n" + text[-half:]


def driver_loader(target, runner, stderr, cases):
    # The same verified image runs once per case. Older drivers give only a
    # shared diagnostic, which the tracker checks again on isolated replays.
    if not stderr.startswith("qemu-") or any(c["ok"] or c.get("skipped") for c in cases):
        return ""
    if any(c.get("detail") for c in cases):
        if not all(c.get("detail") == "exit=255" for c in cases):
            return ""
        line = stderr.partition("\n")[0] + "\n"
        if len(stderr) != len(line) * len(cases) or stderr.count(line) != len(cases):
            return ""
        stderr = line
    return stderr.rstrip("\n") if missing_loader(target, runner, stderr) else ""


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

    def record(self, target, suite, name, failure="", detail="", *, isolation=None):
        key = f"{target}/{suite}"
        counts = self.counts.setdefault(key, {"total": 0, "passed": 0})
        counts["total"] += 1
        if failure:
            gap = dict(target=target, suite=suite, name=name, cluster=failure, detail=excerpt(detail))
            if isolation is not None:
                gap["isolation"] = isolation
            self.gaps.append(gap)
        else:
            counts["passed"] += 1

    def driver_results(self, p, path, target, stderr):
        cases, verified, entry = parse_tests(p, path, target, self.release)
        loader = driver_loader(target, self.targets[target], stderr, cases) if verified else ""
        return cases, verified, entry, loader

    def driver_error(self, target, suite, label, expected, detail, cluster):
        for name in expected.elements() if expected else [""]:
            self.record(target, suite, label + (" / " + name if name else ""), cluster, detail)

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


def print_gaps(result):
    for cluster, count in result["clusters"].items():
        print(f"{count:5} {cluster}")
        for gap in result["gaps"]:
            if gap["cluster"] == cluster:
                note = f"  [replay {gap['isolation']}]" if "isolation" in gap else ""
                print(f"       {gap['target']} {gap['name']}{note}")


def failed_phase(cases, verified):
    # A failed compiler phase replaces the case list before test selection.
    if not verified and len(cases) == 1 and cases[0]["name"] in ("<parse>", "<check>", "<compile>", "<link>"):
        return cases[0]["name"][1:-1]
    return None


def parse_tests(p, path, target, release):
    """A missing row or contradictory process status must not turn into a passing file."""
    data = json.loads(p.stdout, object_pairs_hook=unique_fields)
    if not isinstance(data, dict):
        raise ValueError("expected a test report")
    if "has_main" in data and type(data["has_main"]) is not bool:
        raise ValueError("invalid program entry flag")
    drivers = data.get("verified_drivers")
    if (data.get("target") != target or data.get("release") is not release
            or type(drivers) is not int or drivers not in (0, 1)
            or data.get("backend_verified", False) is not bool(drivers)):
        raise ValueError("missing or inconsistent test driver verification")
    # Child output shares the compiler's stderr and can contain example diagnostics.
    filename = json_path(path)
    cases = data.get("cases", [])
    if not isinstance(cases, list) or not all(
            isinstance(row, dict) and row.get("file") == filename and isinstance(row.get("name"), str)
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
    return cases, bool(drivers), data.get("has_main")
