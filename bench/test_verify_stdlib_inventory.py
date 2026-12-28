#!/usr/bin/env python3
"""Check that the verifier gate keeps the exact cases moved out of library sources."""
from functools import cache
import re
import unittest
from unittest.mock import patch

from ci_regressions import expected_test_cases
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


if __name__ == "__main__":
    unittest.main()
