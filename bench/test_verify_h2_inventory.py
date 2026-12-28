#!/usr/bin/env python3
"""Check HTTP/2 case membership and verified profile selection."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import unittest
from unittest.mock import call, patch

from ci_regressions import expected_test_cases
from direct_linux import TARGETS
import test_verify_h2 as gate

PRIORITY = "tests/qq/h2_priority_settings.qq"


class Http2Inventory(unittest.TestCase):
    def test_equal_count_replacement_cannot_hide_a_required_case(self):
        observed = expected_test_cases(tuple(gate.REQUIRED))
        for name in gate.REQUIRED[PRIORITY]:
            with self.subTest(name=name):
                changed = observed.copy()
                self.assertEqual(changed.pop((PRIORITY, name)), 1)
                changed[PRIORITY, "unrelated priority case"] = 1
                with patch.object(gate, "expected_test_cases", return_value=changed):
                    with self.assertRaisesRegex(ValueError, f"missing required HTTP/2 cases.*{name}"):
                        gate.inventory()

    def test_both_profiles_verify_all_cases_including_new_declarations(self):
        sources = tuple(gate.REQUIRED)
        observed = expected_test_cases(sources)
        observed[PRIORITY, "additional priority case"] = 1
        qq = Path("qq")
        with (patch.object(gate, "expected_test_cases", return_value=observed),
              patch.object(gate, "linux_runnable", return_value=True),
              patch.object(gate, "check", return_value=sum(observed.values())) as check,
              redirect_stdout(StringIO())):
            gate.verify(qq)
        self.assertEqual(check.call_args_list, [
            call(qq, target, False, sources, observed, verify=True, release=release)
            for target in TARGETS for release in (False, True)
        ])


if __name__ == "__main__":
    unittest.main()
