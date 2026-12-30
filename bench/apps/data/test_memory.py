"""Check the isolated memory observation on the measured workload command."""
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import run


class MemoryTest(unittest.TestCase):
    def test_separate_process_inherits_affinity_and_checks_its_output(self):
        original = os.sched_getaffinity(0)
        cpu = min(original)

        def child(argv, *, cwd, timeout):
            self.assertIsNone(cwd)
            self.assertEqual(os.sched_getaffinity(0), {cpu})
            self.assertEqual(argv, [Path("fixture/bin/qq"), "keyed", Path("fixture/policy.toml"),
                                    Path("fixture/requests.csv"), Path("fixture/events.ndjson")])
            return subprocess.CompletedProcess(argv, 0, b"right", b""), 1024

        with patch.object(run, "vmhwm", side_effect=child):
            self.assertEqual(run.memory_sample(Path("fixture"), cpu, "qq", b"right"), 1024)
            self.assertEqual(os.sched_getaffinity(0), original)
            with self.assertRaisesRegex(ValueError, "failed byte comparison"):
                run.memory_sample(Path("fixture"), cpu, "qq", b"wrong")
            self.assertEqual(os.sched_getaffinity(0), original)

    def test_read_launcher_counters_and_keep_both_reasons_for_a_diagnostic(self):
        machine = dict(cpu=2, siblings="2,10", clock_ticks=100)
        siblings = run.isolation.siblings(run.topology(machine))

        def launch(argv, **kwargs):
            self.assertEqual(argv[4:7], ["--siblings", "10", "--"])
            data = b"1000 1024 0 8\n1 2 3 1003 1004 1005\n10 0 0 0 51\n"
            return subprocess.CompletedProcess(argv, 0, b"correct", data)

        with patch.object(run.subprocess, "run", side_effect=launch):
            sample = run.sample(Path("work"), 2, "qq", b"correct", siblings)
        verdict = run.assess([[sample]], machine)
        self.assertEqual(verdict["status"], "diagnostic")
        self.assertEqual(verdict["reads"], [dict(round=1, program="qq", blocks=8)])
        self.assertEqual(verdict["samples_over_limit"], [dict(round=1, program="qq", cpus=[10])])
        sample["sibling_counters"] = None
        sample["input_blocks"] = 0
        self.assertIn("unavailable_samples", run.assess([[sample]], machine))

    def test_page_units_for_the_launcher_and_separate_observer(self):
        result = subprocess.CompletedProcess([], 0, b"right", b"1000 1025 0 0\n")
        cpu = min(os.sched_getaffinity(0))
        with patch.object(run.subprocess, "run", return_value=result), self.assertRaisesRegex(ValueError, "RSS"):
            run.sample(Path("work"), cpu, "qq", b"right")
        with patch.object(run, "vmhwm", return_value=(result, 1025)), self.assertRaisesRegex(ValueError, "RSS"):
            run.memory_sample(Path("work"), cpu, "qq", b"right")


if __name__ == "__main__":
    unittest.main()
