"""Check that a successful package test command ran every requested fixture."""
import json


def require_cases(result, files, name):
    """Each file declares exactly one test with the same name."""
    if result.returncode != 0:
        raise AssertionError(result)
    report = json.loads(result.stdout)
    cases = report["cases"]
    expected = sorted(str(file) for file in files)
    if not expected or report["total"] != len(expected) or report["passed"] != len(expected):
        raise AssertionError(report)
    if report["failed"] != 0 or report.get("skipped"):
        raise AssertionError(report)
    if sorted(case["file"] for case in cases) != expected:
        raise AssertionError((expected, report))
    for case in cases:
        if case["name"] != name or case["ok"] is not True or case.get("skipped"):
            raise AssertionError((name, report))
