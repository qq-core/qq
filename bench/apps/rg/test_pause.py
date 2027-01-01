"""Check that an interrupted search batch leaves saved rounds intact."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import run
from apps import flagship


class QuietWindowTest(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        work = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.marker = work / "hold"
        self.args = SimpleNamespace(work=work, cpus="12", blocks=1, batch=1, tier="repo", query="literal",
                                    cache="warm", pause_file=self.marker)
        self.programs = run.checks.REPO
        self.pages = dict(full=100, byte=100, repo=100, page_size=4096)
        prepared = work / "prepared.json"
        prepared.write_text(json.dumps(dict(vs_rg=True, programs=dict.fromkeys(self.programs),
                                            corpus=dict(tiers={"byte": {"files": 1}}, cache_pages=self.pages))))
        (work / "repo-literal.out").write_bytes(b"expected")
        (work / "repo-coverage.out").write_bytes(b"coverage oracle")
        self.cohort = dict(host=dict(cpus=[12], pagesize=4096, siblings=["12"], clock_ticks=100),
                           prepared_sha256=run.digest(prepared), rounds=dict.fromkeys(run.TIERS, run.BLOCK),
                           runtime={})
        runs = work / "runs"
        runs.mkdir()
        self.dest = runs / "repo-literal-warm.jsonl"
        self.coverage = runs / "coverage.json"
        run.write_rows(self.coverage, [dict(cohort=self.cohort,
                                            tiers={"repo": dict(programs=list(self.programs), workers=1)})])
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(patch.object(run.os, "sched_getaffinity", return_value={12}))
        stack.enter_context(patch.object(run.os, "sched_setaffinity"))
        stack.enter_context(patch.dict(os.environ))
        stack.enter_context(patch.object(run, "host", return_value=self.cohort["host"]))
        stack.enter_context(patch.object(run, "verify"))
        stack.enter_context(patch.object(run, "runtime_identity", return_value={}))
        stack.enter_context(patch.object(run, "sample", side_effect=self.sample))
        stack.enter_context(patch.object(run.checks, "check_search", return_value=900))

    def sample(self, work, name, *args, **kwargs):
        return dict(name=name, ns=1000000, peak_kib=800, involuntary_switches=0,
                    input_blocks=0, pages=100, resident=100)

    def observe_queries(self):
        self.cohort["host"]["siblings"] = ["12,28"]
        run.write_rows(self.coverage, [dict(cohort=self.cohort,
                                            tiers={"repo": dict(programs=list(self.programs), workers=1)})])
        self.args.query = None
        for query in run.fixtures.QUERIES:
            (self.args.work / f"repo-{query}.out").write_bytes(b"expected")
        self.clock = 0

        def observed(*args, **kwargs):
            data = self.sample(*args, **kwargs)
            points = [self.clock + t for t in (0, 1, 2, 1_000_002, 1_000_003, 1_000_004)]
            data["sibling_counters"] = dict(window_ns=points, counters={"28": [100, 200, 100, 200]})
            self.clock += 8_000_000
            return data

        run.sample.side_effect = observed

    def test_comparison_checks_saved_warm_reads_on_completion(self):
        self.observe_queries()
        self.args.query = "literal"
        summary = self.args.work / "summary-repo-literal-warm.json"
        counts = dict.fromkeys((*flagship.SAFETY_CHECKS, "reachable_trust_count"), 0)

        def launch(argv, **kwargs):
            with patch.object(sys, "argv", argv[2:]):
                run.main()
            return 0

        def compare(batch):
            argv = ["flagship.py", "rg", "--compare", str(self.args.work), "--cpus", "12", "--tier", "repo",
                    "--query", "literal", "--cache", "warm", "--batch", str(batch)]
            with patch.object(sys, "argv", argv), patch.object(sys, "platform", "linux"), patch.object(
                    flagship, "check_qq", return_value=counts), patch.object(subprocess, "call", side_effect=launch):
                self.assertEqual(flagship.main(), 0)

        with patch.object(run, "check_runtime"):
            compare(1)
            self.assertFalse(summary.exists())
            first = json.loads(self.dest.read_bytes())
            first["samples"][0]["input_blocks"] = 8
            run.write_rows(self.dest, [first])
            with self.assertRaisesRegex(ValueError, "Warm searches recorded input blocks"):
                compare(run.BLOCK - 1)
            self.assertEqual(len(self.dest.read_bytes().splitlines()), run.BLOCK)
            self.assertFalse(summary.exists())
            run.report(self.args)
            for row in json.loads(summary.read_bytes())["results"]:
                self.assertTrue(row["diagnostic"])
                self.assertNotIn("qq_over_rg_time", row)

    def test_paired_times_preserve_run_order(self):
        self.observe_queries()
        self.args.query = "literal"
        self.args.batch = run.BLOCK
        run.measure(self.args)
        # The second process takes twice as long in every round. The two programs
        # have equal medians, but their paired ratios alternate between 1/2 and 2.
        rows = [json.loads(line) for line in self.dest.read_bytes().splitlines()]
        for row in rows:
            slower = row["samples"][1]
            window = slower["sibling_counters"]["window_ns"]
            window[3:] = [point + slower["ns"] for point in window[3:]]
            slower["ns"] *= 2
        run.write_rows(self.dest, rows)
        with patch.object(run, "check_runtime"):
            run.report(self.args, require_isolation=True)
        summary = self.args.work / "summary-repo-literal-warm.json"
        qq, rg = json.loads(summary.read_bytes())["results"]
        self.assertEqual(qq["median_ms"], rg["median_ms"])
        self.assertNotIn("qq_over_rg_time", qq)
        expected = dict(q1=0.5, median=1.25, q3=2, qq_first_median=0.5, qq_second_median=2)
        self.assertEqual(rg["qq_over_rg_time"], expected)

    def test_report_checks_between_interleaved_query_logs(self):
        self.observe_queries()
        run.measure(self.args)
        self.args.batch = run.BLOCK - 1
        run.measure(self.args)
        with patch.object(run, "check_runtime"):
            run.report(self.args, require_isolation=True)
            summary = self.args.work / "summary-repo-all-warm.json"
            saved = summary.read_bytes()
            self.assertEqual(len(json.loads(saved)["cases"]), len(run.fixtures.QUERIES))
            dest = self.dest.with_name("repo-regex-warm.jsonl")
            duplicate = [dict(json.loads(line), query="regex") for line in self.dest.read_bytes().splitlines()]
            reset = [json.loads(line) for line in dest.read_bytes().splitlines()]
            reset[0]["samples"][0]["sibling_counters"]["counters"]["28"] = [100, 199, 100, 199]
            for rows, reason in ((duplicate, "overlap between samples"), (reset, "decreased between samples")):
                run.write_rows(dest, rows)
                for strict in (False, True):
                    with self.subTest(reason=reason, strict=strict), contextlib.redirect_stdout(io.StringIO()) as out:
                        with self.assertRaisesRegex(ValueError, reason):
                            run.report(self.args, require_isolation=strict)
                        self.assertEqual(out.getvalue(), "")
                        self.assertEqual(summary.read_bytes(), saved)

    def test_resume_checks_saved_and_pending_windows_across_queries(self):
        self.observe_queries()
        run.measure(self.args)
        saved = {path: path.read_bytes() for path in self.dest.parent.iterdir()}
        # Both new windows fit into gaps in the old timeline, after the last literal sample.
        self.args.query = "literal"
        self.clock = 10_000_000
        with self.assertRaisesRegex(ValueError, "overlap between samples"):
            run.measure(self.args)
        self.assertEqual({path: path.read_bytes() for path in self.dest.parent.iterdir()}, saved)

        duplicate = [dict(json.loads(line), query="regex") for line in saved[self.dest].splitlines()]
        run.write_rows(self.dest.with_name("repo-regex-warm.jsonl"), duplicate)
        self.args.query = "rare"
        self.clock = 100_000_000
        with patch.object(run, "ensure_coverage") as coverage:
            with self.assertRaisesRegex(ValueError, "overlap between samples"):
                run.measure(self.args)
            coverage.assert_not_called()

    def test_failed_directory_scan_stops_before_recording(self):
        with (patch("os.scandir", side_effect=PermissionError), patch("os.listdir", side_effect=PermissionError),
              self.assertRaises(PermissionError)):
            run.measure(self.args)
        run.sample.assert_not_called()
        self.assertFalse(self.dest.exists())

    def test_batch_preserves_a_log_changed_during_measurement(self):
        run.measure(self.args)
        prior = self.dest.read_bytes()
        self.dest.unlink()

        def verify(*args, **kwargs):
            if checked.call_count == 2:
                self.dest.write_bytes(prior)

        with patch.object(run, "verify", side_effect=verify) as checked:
            with self.assertRaisesRegex(ValueError, "Saved search rounds changed"):
                run.measure(self.args)
        self.assertEqual(self.dest.read_bytes(), prior)

    def measure_paused(self):
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            with self.assertRaises(SystemExit) as stopped:
                run.measure(self.args)
        self.assertEqual(stopped.exception.code, 75)
        self.assertIn(str(self.marker), errors.getvalue())

    def test_stop_between_programs_of_a_round(self):
        def sample(*args, **kwargs):
            completed = self.sample(*args, **kwargs)
            self.marker.touch()
            return completed

        with patch.object(run, "sample", side_effect=sample) as timed:
            self.measure_paused()
        timed.assert_called_once()
        run.checks.check_search.assert_not_called()
        self.assertFalse(self.dest.exists())

    def test_stop_between_memory_observations(self):
        def memory(*args, **kwargs):
            self.assertTrue(kwargs["memory"])
            self.marker.touch()
            return 900

        with patch.object(run.checks, "check_search", side_effect=memory) as probes:
            self.measure_paused()
        self.assertEqual(run.sample.call_count, len(self.programs))
        probes.assert_called_once()
        self.assertFalse(self.dest.exists())

    def test_stop_between_coverage_jobs_and_resume(self):
        verified = dict(programs=list(self.programs), workers=1)
        run.write_rows(self.coverage, [dict(cohort=self.cohort, tiers={"byte": verified})])
        saved = self.coverage.read_bytes()

        def coverage(*args, **kwargs):
            self.assertEqual(args[2:5], (self.programs[0], "repo", "coverage"))
            self.marker.touch()

        with patch.object(run.checks, "check_search", side_effect=coverage) as probes:
            self.measure_paused()
        probes.assert_called_once()
        run.sample.assert_not_called()
        self.assertEqual(self.coverage.read_bytes(), saved)
        self.assertFalse(self.dest.exists())

        self.marker.unlink()
        run.measure(self.args)
        self.assertEqual(run.read_coverage(self.args.work, dict(vs_rg=True), self.cohort),
                         dict(byte=verified, repo=verified))
        self.assertEqual([call.args[2:5] for call in run.checks.check_search.call_args_list],
                         [(p, "repo", job) for job in ("coverage", "literal") for p in self.programs])

    def test_stop_before_publishing_new_coverage(self):
        self.coverage.unlink()

        def coverage(*args, **kwargs):
            self.assertEqual(args[3:5], ("repo", "coverage"))
            if args[2] == self.programs[-1]:
                self.marker.touch()

        with patch.object(run.checks, "check_search", side_effect=coverage) as probes:
            self.measure_paused()
        self.assertEqual(probes.call_count, len(self.programs))
        run.sample.assert_not_called()
        self.assertFalse(self.coverage.exists())
        self.assertFalse(self.dest.exists())

    def test_placement_change_stops_coverage_and_memory(self):
        self.coverage.unlink()
        for stage in ("coverage", "memory"):
            with self.subTest(stage=stage):
                run.os.sched_getaffinity.return_value = {12}

                def search(*args, **kwargs):
                    if kwargs.get("memory", False) == (stage == "memory"):
                        run.os.sched_getaffinity.return_value = {13}
                    return 900

                with patch.object(run.checks, "check_search", side_effect=search) as calls:
                    with self.assertRaisesRegex(ValueError, "CPU affinity"):
                        run.measure(self.args)
                self.assertEqual(calls.call_count, 1 if stage == "coverage" else len(self.programs) + 1)
                self.assertEqual(self.coverage.exists(), stage == "memory")
                self.assertFalse(self.dest.exists())

    def test_placement_change_aborts_resume_before_next_sample(self):
        run.measure(self.args)
        saved, coverage = self.dest.read_bytes(), self.coverage.read_bytes()

        for api, change, message in (("sched_getaffinity", {12, 13}, "CPU affinity"),
                                     ("getpriority", 10, "Driver scheduling")):
            with self.subTest(api=api), patch.object(os, "getpriority", return_value=0):
                def sample(*args, **kwargs):
                    getattr(os, api).return_value = change
                    return self.sample(*args, **kwargs)

                run.os.sched_getaffinity.return_value = {12}
                with patch.object(run, "sample", side_effect=sample) as timed:
                    with self.assertRaisesRegex(ValueError, message):
                        run.measure(self.args)
                timed.assert_called_once()
                self.assertEqual(self.dest.read_bytes(), saved)
                self.assertEqual(self.coverage.read_bytes(), coverage)

    def test_late_marker_preserves_the_saved_batch_and_resume_order(self):
        run.measure(self.args)
        saved, coverage = self.dest.read_bytes(), self.coverage.read_bytes()

        def verify(*args, **kwargs):
            if checked.call_count == 2:
                self.marker.touch()

        with patch.object(run, "verify", side_effect=verify) as checked:
            self.measure_paused()
        self.assertEqual(checked.call_count, 2)
        self.assertEqual(self.dest.read_bytes(), saved)
        self.assertEqual(self.coverage.read_bytes(), coverage)
        self.marker.unlink()
        run.measure(self.args)
        rows = run.read_rounds(self.dest, self.cohort, self.programs, self.pages)
        self.assertEqual([row["index"] for row in rows], [0, 1])
        self.assertEqual([entry["name"] for entry in rows[1]["samples"]], run.order(self.programs, 1))
        self.assertTrue(self.dest.read_bytes().startswith(saved))


class QuietWindowCliTest(unittest.TestCase):
    def check_pause(self, root, marker):
        work = root / "not-prepared"
        cmd = [sys.executable, "-B", run.HERE / "run.py", "measure",
               work, "--cpus", "12", "--pause-file", marker]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=20,
                                env=dict(os.environ, PYTHONOPTIMIZE=str(sys.flags.optimize)))
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertIn(str(marker), result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertFalse(work.exists())

    def test_active_marker_stops_before_preparation_readback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "hold"
            marker.touch()
            self.check_pause(root, marker)

    def test_marker_path_error_pauses(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            parent = root / "file"
            parent.touch()
            self.check_pause(root, parent / "hold")

    def test_dangling_marker_pauses(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "hold"
            marker.symlink_to(root / "missing")
            self.check_pause(root, marker)


if __name__ == "__main__":
    unittest.main()
