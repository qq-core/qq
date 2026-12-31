"""Check the isolated memory observation on the measured workload command."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import run
from apps import flagship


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

    def test_comparison_saves_diagnostic_reads_and_exits_unsuccessfully(self):
        counts = dict.fromkeys((*flagship.SAFETY_CHECKS, "reachable_trust_count"), 0)

        def launch(argv, **kwargs):
            with patch.object(sys, "argv", argv[2:]):
                return run.main() or 0

        def sample(work, cpu, name, expected, siblings=None):
            return dict(program=name, ns=1000, peak_kib=1024, input_blocks=8 if name == "qq" else 0)

        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "prepared.json").write_text(json.dumps(dict(stream_bytes=run.MIN_BYTES)))
            (work / "expected.out").write_bytes(b"output")
            argv = ["flagship.py", "data", "--compare", tmp, "--cpu", "12"]
            machine = dict(cpu=12, siblings="12", clock_ticks=100)
            with (patch.object(sys, "argv", argv), patch.object(sys, "platform", "linux"),
                  patch.object(run.platform, "machine", return_value="x86_64"), patch.dict(os.environ),
                  patch.object(os, "sched_getaffinity", return_value={12}),
                  patch.object(flagship, "check_qq", return_value=counts), patch.object(subprocess, "call", launch),
                  patch.object(run, "host", return_value=machine), patch.object(run, "verify"),
                  patch.object(run, "sample", sample), patch.object(run, "memory_sample", return_value=1024),
                  redirect_stdout(StringIO()) as out):
                status = flagship.main()
            saved = json.loads((work / "results.json").read_bytes())
            self.assertEqual(len(saved["cpu_isolation"]["reads"]), run.BLOCK)
            self.assertEqual(saved["cpu_isolation"]["status"], "diagnostic")
            self.assertIn("Diagnostic only", out.getvalue())
            self.assertEqual(status, 1)

    def test_page_units_for_the_launcher_and_separate_observer(self):
        result = subprocess.CompletedProcess([], 0, b"right", b"1000 1025 0 0\n")
        cpu = min(os.sched_getaffinity(0))
        with patch.object(run.subprocess, "run", return_value=result), self.assertRaisesRegex(ValueError, "RSS"):
            run.sample(Path("work"), cpu, "qq", b"right")
        with patch.object(run, "vmhwm", return_value=(result, 1025)), self.assertRaisesRegex(ValueError, "RSS"):
            run.memory_sample(Path("work"), cpu, "qq", b"right")


if __name__ == "__main__":
    unittest.main()
