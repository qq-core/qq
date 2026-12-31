#!/usr/bin/env python3
"""Check the verifier gate's case and profile evidence."""
from functools import cache
import json
from pathlib import Path
import re
from subprocess import CompletedProcess
import unittest
from unittest.mock import patch

from ci_regressions import expected_test_cases
import test_stdlib_inline as inline
import test_verify_stdlib as gate


source_cases = cache(expected_test_cases)


class MovedCases(unittest.TestCase):
    def reject_change(self, path, diagnostic, *, remove=(), add=()):
        def read_cases(sources):
            cases = source_cases(sources).copy()
            if path in sources:
                for name in remove:
                    self.assertEqual(cases.pop((path, name), 0), 1)
                cases.update((path, name) for name in add)
            return cases

        with patch.object(gate, "expected_test_cases", read_cases):
            with self.assertRaisesRegex(ValueError, diagnostic):
                tuple(gate.inventory())

    def test_moved_cases(self):
        tuple(gate.inventory())
        for original, (stem, names) in gate.MOVED_CASES.items():
            driver = f"tests/qq/{stem}.qq"
            for name in names:
                missing = f"{re.escape(driver)} missing required cases.*{re.escape(name)}"
                with self.subTest(driver=driver, case=name, change="missing"):
                    self.reject_change(driver, missing, remove=(name,))
                with self.subTest(driver=driver, case=name, change="renamed"):
                    self.reject_change(driver, missing, remove=(name,), add=("unrelated case",))
                with self.subTest(driver=driver, case=name, change="duplicated"):
                    self.reject_change(driver, "duplicate inline cases", add=(name,))
                with self.subTest(driver=driver, case=name, change="also left inline"):
                    self.reject_change(original, "still declares moved cases", add=(name,))

    def test_private_gzip_case(self):
        name = "empty dynamic blocks count toward small_blocks to cap pair-table churn"
        self.reject_change("std/gzip.qq", f"missing required cases.*{name}",
                           remove=(name,), add=("unrelated internal case",))

    def test_boundary_cases(self):
        for path, names in gate.BOUNDARY_CASES.items():
            for name in names:
                with self.subTest(driver=path, case=name):
                    self.reject_change(path, f"{re.escape(path)} missing required cases.*{re.escape(name)}",
                                       remove=(name,), add=("unrelated boundary case",))


class ProfileEvidence(unittest.TestCase):
    def test_verified_profiles_require_exact_driver_count(self):
        (sources, expected), = [(sources, expected) for sources, expected, dev in gate.inventory() if dev]
        self.check_profiles(sources, expected, len(sources))

    def test_sort_filter_counts_drivers_with_matches(self):
        sources, expected = inline.sort_selection()
        self.assertEqual(sources, ("-k", "sort", *inline.SORT_CASES))
        names = source_cases(tuple(inline.SORT_CASES))
        self.assertEqual(names, {case: n for case, n in inline.EXPECTED.items() if case[0] in inline.SORT_CASES})
        self.assertEqual(expected, {case: n for case, n in names.items() if "sort" in case[1]})
        self.assertEqual((len(inline.SORT_CASES), len(names), len(expected)), (4, 8, 5))
        runs = []
        empty = {}

        def respond(command, **kwargs):
            self.assertEqual(command[-3:-1], ["-k", "sort"])
            path = command[-1]
            cases = [{"file": p, "name": n, "ok": True} for p, n in expected if p == path]
            report = dict(total=len(cases), passed=len(cases), failed=0, release=False,
                          target="x86_64-linux", verified_drivers=int(bool(cases)))
            if cases:
                report.update(backend_verified=True, cases=cases)
            else:
                report.update(empty)
            runs.append((path, report["verified_drivers"]))
            return CompletedProcess(command, 0, json.dumps(report), "")
        with patch.object(inline.subprocess, "run", side_effect=respond):
            self.assertEqual(inline.check(Path("qq"), "x86_64-linux", False, sources, expected,
                                          verify=True, release=False), 5)
        self.assertEqual(runs, list(zip(inline.SORT_CASES, (1, 0, 1, 1))))

        for empty in ({"verified_drivers": 1}, {"backend_verified": True}, {"verified_drivers": False}):
            with self.subTest(empty=empty), patch.object(inline.subprocess, "run", side_effect=respond):
                with self.assertRaisesRegex(ValueError, "expected 0 verified dev drivers"):
                    inline.check(Path("qq"), "x86_64-linux", False, sources, expected, verify=True, release=False)

    def test_owner_filter_counts_drivers_with_matches(self):
        sources, expected = gate.owner_batch()
        self.check_profiles(sources, expected, 2)

    def check_profiles(self, sources, expected, drivers):
        cases = [{"file": path, "name": name, "ok": True} for path, name in expected]
        report = dict(cases=cases, total=len(cases), passed=len(cases), failed=0, skipped=0,
                      target="x86_64-linux", backend_verified=True, verified_drivers=drivers)
        for release in (False, True):
            def check_run(payload):
                with patch.object(inline.subprocess, "run", return_value=CompletedProcess(
                    [], 0, json.dumps(payload), "",
                )) as run:
                    count = inline.check(Path("qq"), "x86_64-linux", False, sources, expected,
                                         verify=True, release=release)
                    command = run.call_args.args[0]
                self.assertEqual("--release" in command, release)
                self.assertIn("--verify-output", command)
                self.assertIn("--no-cache", command)
                self.assertEqual(tuple(command[-len(sources):]), sources)
                self.assertEqual(count, len(cases))

            good = dict(report, release=release)
            check_run(good)
            profile = "release" if release else "dev"
            for change in (
                {"release": not release},
                {"backend_verified": False, "verified_drivers": 0},
                {"verified_drivers": drivers - 1},
                {"verified_drivers": drivers + 1},
                {"verified_drivers": len(cases)},
            ):
                with self.subTest(profile=profile, change=change):
                    with self.assertRaisesRegex(ValueError, f"expected {drivers} verified {profile} drivers"):
                        check_run(good | change)


if __name__ == "__main__":
    unittest.main()
