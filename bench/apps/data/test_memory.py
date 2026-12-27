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


if __name__ == "__main__":
    unittest.main()
