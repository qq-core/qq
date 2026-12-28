"""Workspace command results and shared lock checks."""
import subprocess


def output(tool, cwd, config, *args, code=0, timeout=30):
    result = subprocess.run([tool, *args], cwd=cwd, env=config, capture_output=True, text=True, timeout=timeout)
    if result.returncode != code or result.stderr:
        raise AssertionError((code, result))
    return result.stdout


def expect(actual, expected):
    if actual != expected:
        raise AssertionError((actual, expected))


def no_locks(*directories):
    for directory in directories:
        lock = directory / "qq.lock"
        if lock.exists():
            raise AssertionError(("unexpected lock", lock))


def passed(report, count):
    if report["total"] != count or report["passed"] != count or report["failed"] or report.get("skipped"):
        raise AssertionError(report)
    cases = report["cases"]
    if len(cases) != count or any(case["ok"] is not True or case.get("skipped") for case in cases):
        raise AssertionError(report)
