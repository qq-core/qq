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
from apps import flagship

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
        return [dict(round=index // 2, position=index % 2, binary="qq", ns=NS, rss_kib=4096, input_blocks=0,
                     mode=run.MODES[index % 2], sibling_counters=window(index)) for index in range(12)]

    def verdict(self, rows, topology=TOPOLOGY):
        memory = {"qq": dict.fromkeys(run.MODES, 4096)}
        return ISOLATION.assess(dict(cpus=[0], cpu_topology=topology, samples=rows, vmhwm_kib=memory))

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
                with self.assertRaisesRegex(ValueError, r"above 1% overall for qq --durable on sibling CPU 16"):
                    ISOLATION.require_qualified(verdict, "hash")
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
        with self.assertRaisesRegex(ValueError, r"1 sample above 5%.*round 6 for qq --durable on sibling CPU 16"):
            ISOLATION.require_qualified(verdict, "hash")
        rows[-1]["sibling_counters"] = None
        self.assertEqual(self.verdict(rows)["unavailable_samples"], [dict(round=6, program="qq --durable")])
        with self.assertRaisesRegex(ValueError, r"missing.*round 6 for qq --durable"):
            ISOLATION.require_qualified(self.verdict(rows), "hash")
        with self.assertRaisesRegex(ValueError, "Unexpected counters"):
            self.verdict(rows, dict(TOPOLOGY, siblings=["0"]))


class ReplayTest(unittest.TestCase):
    def setUp(self):
        self.fixture = test_report.ReportTest()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.fixture.info["host_cpus"] = [0, 16]
        self.fixture.meta.write_text(json.dumps(self.fixture.info))

    def measure(self, busy=0, input_blocks=0, *, launch=None, peak=None):
        serial = 0

        def sample(*args, siblings, **kwargs):
            nonlocal serial
            self.assertEqual(siblings, [16])
            sample = self.fixture.sample(*args, **kwargs)
            sample.update(ns=NS, sibling_counters=window(serial, serial * busy, busy=busy))
            if serial == 1:
                sample["input_blocks"] = input_blocks
                if peak is not None:
                    sample["rss_kib"] = peak
            serial += 1
            return sample

        with (patch.object(ISOLATION, "read_topology", return_value=TOPOLOGY),
              patch.object(run, "run_binary", side_effect=sample)):
            if launch is None:
                run.measure(self.fixture.args)
            else:
                launch()
        return serial

    def test_only_ordinary_edge_runs_allow_missing_vmhwm(self):
        case = self.fixture
        work = case.args.work
        case.args.variant = "edge"
        case.entry.parent.rename(work / "tree/edge")
        (work / "reference/small.manifest").rename(work / "reference/edge.manifest")
        case.info["fixtures"]["edge"] = case.info["fixtures"].pop("small")
        case.meta.write_text(json.dumps(case.info))

        def observe(command, **kwargs):
            result, peak = case.observe(command, **kwargs)
            missing = command[0].name == "qq" and command[-1] == "--durable"
            return result, None if missing else peak

        with (patch.dict(run.EXPECTED, edge=run.EXPECTED["small"]), patch.object(run, "vmhwm", observe)):
            for action in (self.measure, lambda: run.report(case.args)):
                with self.subTest(action=action), contextlib.redirect_stdout(io.StringIO()) as output:
                    action()
                    self.assertIn("VmHWM n/a for qq --durable", output.getvalue())
                    self.assertNotIn("median ms", output.getvalue())
            case.args.require_isolation = True
            with self.assertRaisesRegex(ValueError, "VmHWM"):
                run.report(case.args)
            with (patch.object(case, "sample", side_effect=AssertionError("timing started")),
                  self.assertRaisesRegex(ValueError, "VmHWM")):
                self.measure()

    def test_flagship_comparison_keeps_rejected_samples_out_of_results(self):
        def dispatch(argv, *, env):
            with patch.object(sys, "argv", argv[2:]):
                return run.main()

        fixture = self.fixture
        args = ["flagship.py", "hash", "--compare", str(fixture.args.work), "small", "--cpus", "0"]
        with (patch.object(sys, "platform", "linux"), patch.object(sys, "argv", args),
              patch.object(flagship, "check_qq", return_value=fixture.info["qq_safety"]),
              patch.object(flagship.subprocess, "call", side_effect=dispatch)):
            self.measure(launch=flagship.main)
            saved = fixture.result.read_bytes(), fixture.receipt.read_bytes()
            with self.assertRaisesRegex(ValueError, "8 blocks"):
                self.measure(input_blocks=8, launch=flagship.main)
            self.assertEqual((fixture.result.read_bytes(), fixture.receipt.read_bytes()), saved)
            rejected, = fixture.args.work.glob("diagnostic-*")
            result = json.loads((rejected / "results" / fixture.result.name).read_bytes())
            self.assertEqual(result["samples"][1]["input_blocks"], 8)

    def test_sibling_outside_prepared_host(self):
        fixture = self.fixture
        fixture.args.require_isolation = True
        self.measure()
        saved = json.loads(fixture.result.read_bytes())
        saved["cpu_topology"]["siblings"] = ["0,17"]
        for sample in saved["samples"]:
            counters = sample["sibling_counters"]["counters"]
            counters["17"] = counters.pop("16")
        run.hash_report.write_report(fixture.args.work, saved)
        with self.assertRaisesRegex(ValueError, "CPU metadata"):
            run.report(fixture.args)
        with (patch.object(ISOLATION, "read_topology", return_value=saved["cpu_topology"]),
              patch.object(run, "run_binary", side_effect=AssertionError("warmup started")),
              self.assertRaisesRegex(ValueError, "CPU metadata")):
            run.measure(fixture.args)

    def test_scheduling_changes_stop_before_another_program_runs(self):
        fixture = self.fixture
        fixture.args.require_isolation = True
        self.measure()
        saved = fixture.result.read_bytes(), fixture.receipt.read_bytes()
        for warmup in (True, False):
            with self.subTest(warmup=warmup), patch.object(os, "getpriority", return_value=0) as nice:
                launch = run.vmhwm if warmup else fixture.sample

                def change(*args, **kwargs):
                    result = launch(*args, **kwargs)
                    nice.return_value = 10
                    return result

                target = (run, "vmhwm") if warmup else (fixture, "sample")
                with patch.object(*target, side_effect=change) as calls:
                    with self.assertRaisesRegex(ValueError, "Driver scheduling"):
                        self.measure()
                    self.assertEqual(calls.call_count, 1)
                self.assertEqual((fixture.result.read_bytes(), fixture.receipt.read_bytes()), saved)

    def test_replay_checks_saved_scheduling_independently_of_the_current_driver(self):
        fixture = self.fixture
        fixture.args.require_isolation = True
        with patch.object(os, "getpriority", return_value=7):
            self.measure()
        data = json.loads(fixture.result.read_bytes())
        self.assertEqual(data["driver_scheduler"]["nice"], 7)
        with patch.object(os, "getpriority", side_effect=AssertionError("offline replay")):
            run.report(fixture.args)
            data["driver_scheduler"]["nice"] = 20
            run.hash_report.write_report(fixture.args.work, data)
            with self.assertRaisesRegex(ValueError, "scheduling"):
                run.report(fixture.args)

    def test_measure_and_strict_replay_use_the_same_raw_evidence(self):
        fixture = self.fixture
        fixture.args.require_isolation = True
        with contextlib.redirect_stdout(io.StringIO()) as output:
            serial = self.measure()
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
                if variant == "contended":
                    self.assertIn(f"round {row['round'] + 1} for {row['binary']} {row['mode']} on sibling CPU 16",
                                  output.getvalue())
                self.assertNotIn("median ms", output.getvalue())
                fixture.args.require_isolation = True
                with (contextlib.redirect_stdout(io.StringIO()) as output,
                      self.assertRaisesRegex(ValueError, "failed the isolation checks")):
                    run.report(fixture.args)
                self.assertEqual(output.getvalue(), "")
                fixture.args.require_isolation = False

    def test_one_block_read_keeps_the_entire_series_diagnostic(self):
        fixture = self.fixture
        with contextlib.redirect_stdout(io.StringIO()) as live:
            total = self.measure(input_blocks=8)
        saved = json.loads(fixture.result.read_bytes())
        self.assertEqual(len(saved["samples"]), total)
        self.assertEqual(saved["samples"][1]["input_blocks"], 8)
        with contextlib.redirect_stdout(io.StringIO()) as replay:
            run.report(fixture.args)
        for output in (live, replay):
            self.assertIn("8 blocks", output.getvalue())
            self.assertNotIn("median ms", output.getvalue())
        fixture.args.require_isolation = True
        with self.assertRaisesRegex(ValueError, "8 blocks"):
            run.report(fixture.args)
        for value in (None, False, 0.0, -1, 1 << 63):
            saved["samples"][1]["input_blocks"] = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "invalid sample measurement"):
                run.validate_sample_coverage(saved)

    def test_rejected_measurements_keep_separate_counters_and_replay_offline(self):
        fixture = self.fixture
        args = fixture.args
        args.require_isolation = True
        self.measure()
        saved = fixture.result.read_bytes(), fixture.receipt.read_bytes()
        self.assertFalse(list(args.work.glob("diagnostic-*")))
        attempts = {}
        # The 64 MiB limit also applies when sibling checks are optional.
        for busy, peak, strict in ((6, None, True), (8, None, True), (0, 65_536, False), (6, 65_540, True)):
            args.require_isolation = strict
            with (contextlib.redirect_stdout(io.StringIO()) as output,
                  self.assertRaisesRegex(ValueError, "failed the isolation checks") as failure):
                self.measure(busy, peak=peak)
            self.assertEqual(output.getvalue(), "")
            self.assertEqual((fixture.result.read_bytes(), fixture.receipt.read_bytes()), saved)
            new = set(args.work.glob("diagnostic-*")) - attempts.keys()
            self.assertEqual(len(new), 1)
            attempt = new.pop()
            self.assertIn(f"--diagnostic {attempt.name}", "\n".join(failure.exception.__notes__))
            attempts[attempt] = busy, peak

        args.require_isolation = True
        with patch.object(ISOLATION, "read_topology", side_effect=AssertionError("offline replay")):
            for attempt, (busy, peak) in attempts.items():
                [(name, data)] = run.hash_report.read_reports(attempt)
                self.assertEqual(name, fixture.result.name)
                self.assertEqual([s["sibling_counters"] for s in data["samples"]],
                                 [window(i, i * busy, busy=busy) for i in range(run.BLOCK ** 2)])
                args.diagnostic = attempt.name
                with (contextlib.redirect_stdout(io.StringIO()) as output,
                      self.assertRaisesRegex(ValueError, "failed the isolation checks")):
                    run.report(args)
                self.assertEqual(output.getvalue(), "")
                argv = ["run.py", "report", str(args.work), "--diagnostic", attempt.name]
                with patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()) as output:
                    run.main()
                self.assertIn("Timing is diagnostic.", output.getvalue())
                self.assertNotIn("median ms", output.getvalue())
                if peak is not None:
                    self.assertEqual(data["samples"][1]["rss_kib"], peak)
                    self.assertIn(f"{peak} KiB", output.getvalue())
                result = attempt / "results" / name
                result.write_bytes(result.read_bytes() + b" ")
                with self.assertRaisesRegex(ValueError, "result receipt mismatch"):
                    run.report(args)

    def test_diagnostic_replay_refuses_aliases_and_qualified_results(self):
        args = self.fixture.args
        self.measure()
        directory = args.work / "diagnostic-copy"
        shutil.copytree(self.fixture.result.parent, directory / "results")
        (args.work / "diagnostic-link").symlink_to(directory)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            args.diagnostic = directory.name
            with self.assertRaisesRegex(ValueError, "did not fail"):
                run.report(args)
            for args.diagnostic in ("diagnostic-link", "diagnostic-copy/..", str(directory)):
                with self.assertRaisesRegex(ValueError, "diagnostic directory"):
                    run.report(args)
        self.assertEqual(output.getvalue(), "")

    def test_failed_diagnostic_write_preserves_the_isolation_error(self):
        args = self.fixture.args
        args.require_isolation = True
        with (patch.object(ISOLATION, "read_topology", return_value=TOPOLOGY),
              patch.object(run.hash_report, "write_report", side_effect=OSError("disk full")),
              self.assertRaisesRegex(ValueError, "failed the isolation checks") as failure):
            run.measure(args)
        self.assertIn("disk full", "\n".join(getattr(failure.exception, "__notes__", [])))
        self.assertFalse(self.fixture.result.parent.exists())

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
                  self.assertRaisesRegex(ValueError, "failed the isolation checks")):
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
                    sample = ISOLATION.run_timer(args, siblings=siblings, timeout=10, env=None, umask=0o077)
                    self.assertGreater(sample["ns"], 0)
                    self.assertGreater(sample["rss_kib"], 0)
                    self.assertGreater(sample["minor_faults"], 0)
                    self.assertGreaterEqual(sample["input_blocks"], 0)
                    self.assertIsNone(sample.get("sibling_counters"))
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
