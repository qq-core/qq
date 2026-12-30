"""Validate direct test reports and keep ranked failures separate from blocked runs."""
from collections import Counter
import json
from pathlib import Path
import re
import subprocess

from direct_host import OutputMismatch, unique_fields
from safety_matrix_eval import TRAP_RE

LOADER = re.compile(r"qemu-[\w-]+: Could not open '/[^'\n]*/ld[^'/\n]*': No such file or directory")


def runtime_diagnostic(stderr, default, *, status=None):
    # Verified test drivers report a failed case without its individual exit code.
    if LOADER.fullmatch(stderr.strip()):
        return "missing loader"
    # Direct binaries emit two hex digits. The matrix also recognizes interpreter and C diagnostics.
    if (status in (None, 1) and (trap := TRAP_RE.search(stderr))
            and re.fullmatch(r"0x[0-9a-fA-F]{2}", trap[1] or "")):
        return "trap/" + trap[1]
    return default


def runtime_failure(error, source):
    if isinstance(error, (subprocess.TimeoutExpired, TimeoutError)):
        return "timeout"
    default = "output/" + Path(source).stem
    if isinstance(error, OutputMismatch) and error.status:
        return runtime_diagnostic(error.stderr, default, status=error.status)
    return default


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
    if "has_main" in data and type(data["has_main"]) is not bool:
        raise ValueError("invalid program entry flag")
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
    return cases, bool(drivers), data.get("has_main")
