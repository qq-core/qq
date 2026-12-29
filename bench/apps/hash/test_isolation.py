"""Exercise hash counter collection and the saved timing admission rules."""
import contextlib
import ctypes
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import run
import test_report

ISOLATION = run.hash_isolation
NS = 1_000_000_000
TOPOLOGY = dict(siblings=["0,16"], clock_ticks=100)
CLANG = shutil.which("clang")


def window(serial, busy0=0, runtime0=0, busy=0, runtime=0):
    offset = serial * 2 * NS
    return dict(window_ns=[offset + t for t in (10, 20, 30, 30 + NS, 40 + NS, 50 + NS)],
                counters={"16": [busy0, runtime0, busy0 + busy, runtime0 + runtime]})


class CountersTest(unittest.TestCase):
    def make_rows(self):
        return [dict(round=index // 2, position=index % 2, binary="qq", ns=NS,
                     mode=run.MODES[index % 2], sibling_counters=window(index)) for index in range(12)]

    def verdict(self, rows, topology=TOPOLOGY):
        return ISOLATION.assess(dict(cpus=[0], cpu_topology=topology, samples=rows))

    def test_durable_load_cannot_be_diluted_by_other_mode(self):
        for busy, runtime in ((2, 0), (0, 20_000_000)):
            with self.subTest(busy=busy, runtime=runtime):
                rows = self.make_rows()
                for index, row in enumerate(rows):
                    preceding = index // 2
                    delta = index % 2
                    row["sibling_counters"] = window(index, preceding * busy, preceding * runtime,
                                                     delta * busy, delta * runtime)
                verdict = self.verdict(rows[::-1])
                self.assertEqual(verdict["status"], "diagnostic")
                self.assertEqual(verdict["samples_over_limit"], [])
                self.assertEqual(verdict["programs_over_limit"], {"qq --durable": [16]})
        self.assertEqual(self.verdict(self.make_rows())["status"], "qualified")

    def test_saved_counter_windows_cannot_overlap_or_restart_between_rounds(self):
        rows = self.make_rows()
        rows[2]["sibling_counters"] = window(1)
        with self.assertRaisesRegex(ValueError, "overlap between samples"):
            self.verdict(rows)
        rows[1]["sibling_counters"] = window(1, runtime=1)
        rows[2]["sibling_counters"] = window(2)
        with self.assertRaisesRegex(ValueError, "decreased between samples on CPU 16"):
            self.verdict(rows)

    def test_single_window_and_missing_counters_disqualify(self):
        rows = self.make_rows()
        rows[-1]["sibling_counters"] = window(11, runtime=50_000_001)
        verdict = self.verdict(rows)
        self.assertEqual(verdict["samples_over_limit"], [dict(round=6, program="qq --durable", cpus=[16])])
        self.assertEqual(verdict["programs_over_limit"], {})
        rows[-1]["sibling_counters"] = None
        self.assertEqual(self.verdict(rows)["unavailable_samples"], [dict(round=6, program="qq --durable")])
        with self.assertRaisesRegex(ValueError, "Unexpected counters"):
            self.verdict(rows, dict(TOPOLOGY, siblings=["0"]))


class ReplayTest(unittest.TestCase):
    def setUp(self):
        self.fixture = test_report.ReportTest()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def test_measure_and_strict_replay_use_the_same_raw_evidence(self):
        fixture = self.fixture
        serial = 0

        def sample(*args, siblings, **kwargs):
            nonlocal serial
            self.assertEqual(siblings, [16])
            _, rss, faults, _ = fixture.sample(*args, **kwargs)
            evidence = window(serial)
            serial += 1
            return NS, rss, faults, evidence

        fixture.args.require_isolation = True
        with (patch.object(ISOLATION, "read_topology", return_value=TOPOLOGY),
              patch.object(run, "run_binary", side_effect=sample)):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                run.measure(fixture.args)
            self.assertIn("Passed the sibling CPU counter checks.", output.getvalue())
            self.assertIn("median ms", output.getvalue())
            with (contextlib.redirect_stdout(io.StringIO()) as output,
                  patch.object(ISOLATION, "read_topology", side_effect=AssertionError("offline replay"))):
                run.report(fixture.args)
            self.assertIn("median ms", output.getvalue())
            original = json.loads(fixture.result.read_bytes())
            self.assertEqual(original["cpu_topology"], TOPOLOGY)
            self.assertEqual(original["samples"][0]["sibling_counters"], window(0))

        fixture.args.require_isolation = False
        for variant in ("legacy", "contended"):
            with self.subTest(variant=variant):
                data = json.loads(json.dumps(original))
                if variant == "legacy":
                    del data["cpu_topology"]
                    for row in data["samples"]:
                        del row["sibling_counters"]
                else:
                    row = data["samples"][-1]
                    row["sibling_counters"] = window(serial - 1, busy=6)
                run.hash_report.write_report(fixture.args.work, data)
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    run.report(fixture.args)
                self.assertIn("Timing is diagnostic.", output.getvalue())
                self.assertNotIn("median ms", output.getvalue())
                fixture.args.require_isolation = True
                with (contextlib.redirect_stdout(io.StringIO()) as output,
                      self.assertRaisesRegex(ValueError, "failed the sibling CPU counter checks")):
                    run.report(fixture.args)
                self.assertEqual(output.getvalue(), "")
                fixture.args.require_isolation = False

    def test_strict_measurement_preserves_the_previous_receipt(self):
        fixture = self.fixture
        with patch.object(ISOLATION, "read_topology", return_value=TOPOLOGY):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                run.measure(fixture.args)
            self.assertNotIn("median ms", output.getvalue())
            [(name, data)] = run.hash_report.read_reports(fixture.args.work)
            self.assertEqual(name, fixture.result.name)
            self.assertTrue(all(s["sibling_counters"] is None for s in data["samples"]))
            saved = fixture.result.read_bytes(), fixture.receipt.read_bytes()
            fixture.args.require_isolation = True
            with (contextlib.redirect_stdout(io.StringIO()) as output,
                  self.assertRaisesRegex(ValueError, "failed the sibling CPU counter checks")):
                run.measure(fixture.args)
            self.assertEqual(output.getvalue(), "")
            self.assertEqual((fixture.result.read_bytes(), fixture.receipt.read_bytes()), saved)


@unittest.skipUnless(sys.platform == "linux" and CLANG, "Requires Linux and Clang")
class TimerTest(unittest.TestCase):
    def build_timer(self, work):
        timer = Path(work) / "timer"
        source = Path(run.HERE) / "timer.c"
        subprocess.run([CLANG, "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", source, "-o", timer],
                       check=True, timeout=30)
        return timer

    def test_legacy_timer_and_missing_counter_output(self):
        with tempfile.TemporaryDirectory() as temp:
            timer = self.build_timer(temp)
            child = Path(sys.executable)
            args = [timer, child, "-I", "-c", "pass"]
            for siblings in ([], [2_147_483_647]):
                with self.subTest(siblings=siblings):
                    ns, rss, faults, evidence = ISOLATION.run_timer(args, siblings=siblings, timeout=10,
                                                                  env=None, umask=0o077)
                    self.assertGreater(ns, 0)
                    self.assertGreater(rss, 0)
                    self.assertGreater(faults, 0)
                    self.assertIsNone(evidence)
            bad = [timer, "--siblings", "0", "0", "--", child, "-I", "-c", "print('unexpected')"]
            result = subprocess.run(bad, capture_output=True, timeout=10)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (2, b"", b""))

    def test_timeout_stops_the_workload(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        timer = self.build_timer(temp.name)
        # Adopt the orphan so the test observes its exit and always reaps it.
        prctl = ctypes.CDLL(None, use_errno=True).prctl
        prctl.argtypes = [ctypes.c_int] + [ctypes.c_ulong] * 4
        set_subreaper, get_subreaper = 36, 37
        saved = ctypes.c_int()
        self.assertEqual(prctl(get_subreaper, ctypes.addressof(saved), 0, 0, 0), 0, ctypes.get_errno())
        self.assertEqual(prctl(set_subreaper, 1, 0, 0, 0), 0, ctypes.get_errno())
        self.addCleanup(prctl, set_subreaper, saved.value, 0, 0, 0)
        gate = Path(temp.name) / "publish"
        late = Path(temp.name) / "late-manifest"
        os.mkfifo(gate)
        # The gate lets a surviving workload publish only after the caller times out.
        writer = os.open(gate, os.O_RDWR)
        self.addCleanup(os.close, writer)
        workload = ("import os, sys\n"
                    "from pathlib import Path\n"
                    "with open(sys.argv[1], 'rb') as gate:\n"
                    "    print(os.getpid(), flush=True)\n"
                    "    if gate.read(1): Path(sys.argv[2]).write_text('late')\n")
        args = [timer, Path(sys.executable), "-I", "-c", workload, gate, late]
        try:
            with self.assertRaises(subprocess.TimeoutExpired) as timed_out:
                ISOLATION.run_timer(args, siblings=(), timeout=2, env=None, umask=0o077)
        finally:
            os.write(writer, b"x")
        self.assertTrue(timed_out.exception.stdout, "workload never started")
        _, status = os.waitpid(int(timed_out.exception.stdout), 0)
        self.assertEqual((os.waitstatus_to_exitcode(status), late.exists()), (-signal.SIGKILL, False))


if __name__ == "__main__":
    unittest.main()
