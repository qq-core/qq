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


class QuietWindowTest(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        work = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.marker = work / "hold"
        self.args = SimpleNamespace(work=work, cpus="12", blocks=1, batch=1, tier="repo", query="literal",
                                    cache="warm", pause_file=self.marker)
        self.programs = run.checks.REPO
        self.pages = dict(byte=100, repo=100, page_size=4096)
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

    def test_widened_mask_aborts_resume_before_next_sample(self):
        run.measure(self.args)
        saved, coverage = self.dest.read_bytes(), self.coverage.read_bytes()

        def sample(*args, **kwargs):
            run.os.sched_getaffinity.return_value = {12, 13}
            return self.sample(*args, **kwargs)

        with patch.object(run, "sample", side_effect=sample) as timed:
            with self.assertRaisesRegex(ValueError, "CPU affinity"):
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
