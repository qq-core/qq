"""Check cooperative stops during hash measurements."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import run
import test_report


class QuietWindowTest(unittest.TestCase):
    def setUp(self):
        self.fixture = test_report.ReportTest()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.args = self.fixture.args
        self.pause = self.args.pause_file = self.args.work / "hold"

    def measure_paused(self):
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            with self.assertRaises(SystemExit) as stopped:
                run.measure(self.args)
        self.assertEqual(stopped.exception.code, 75)
        self.assertIn(str(self.pause), errors.getvalue())

    def test_warmup_finishes_and_verifies_before_pausing(self):
        for correct in (True, False):
            with self.subTest(correct=correct):
                self.pause.unlink(missing_ok=True)

                def warmup(command, *args, **kwargs):
                    completed = self.fixture.observe(command, *args, **kwargs)
                    if not correct:
                        (self.args.work / command[2]).write_bytes(b"incorrect manifest")
                    self.pause.touch()
                    return completed

                with (patch.object(run, "vmhwm", side_effect=warmup) as warmups,
                      patch.object(run, "run_binary", side_effect=AssertionError("timing started"))):
                    if correct:
                        self.measure_paused()
                    else:
                        with self.assertRaisesRegex(AssertionError, "warmup failed"):
                            run.measure(self.args)
                warmups.assert_called_once()
                self.assertFalse(self.fixture.result.parent.exists())
                self.assertFalse((self.args.work / warmups.call_args.args[0][2]).parent.exists())

    def test_timed_pause_preserves_existing_result_and_receipt(self):
        run.measure(self.args)
        files = (self.fixture.result, self.fixture.receipt)
        saved = [path.read_bytes() for path in files]

        def sample(*args, **kwargs):
            measured = self.fixture.sample(*args, **kwargs)
            self.pause.touch()
            return measured

        with (patch.object(run, "run_binary", side_effect=sample) as timed,
              patch.object(run, "manifest_matches", wraps=run.manifest_matches) as verified):
            self.measure_paused()
        timed.assert_called_once()
        self.assertEqual(verified.call_count, run.BLOCK + 1)
        self.assertFalse(timed.call_args.args[3].parent.exists())
        self.assertEqual([path.read_bytes() for path in files], saved)
        self.pause.unlink()
        run.measure(self.args)
        run.report(self.args)

    def test_marker_from_final_verification_blocks_publication(self):
        verify_reference = run.verified_reference
        count = 0

        def verify(*args, **kwargs):
            nonlocal count
            result = verify_reference(*args, **kwargs)
            count += 1
            if count == 2:
                self.pause.touch()
            return result

        with (patch.object(run, "verified_reference", side_effect=verify),
              patch.object(run.hash_report, "write_report", side_effect=AssertionError("published"))):
            self.measure_paused()
        self.assertEqual(count, 2)
        self.assertFalse(self.fixture.result.parent.exists())


class QuietWindowCliTest(unittest.TestCase):
    def test_active_marker_stops_before_opening_prepared_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "hold"
            marker.touch()
            work = root / "not-prepared"
            for path in (marker, marker / "hold"):
                command = [sys.executable, "-B", run.HERE / "run.py", "measure",
                           work, "small", "--pause-file", path]
                done = subprocess.run(command, capture_output=True, text=True, timeout=20,
                                      env=dict(os.environ, PYTHONOPTIMIZE=str(sys.flags.optimize)))
                self.assertEqual(done.returncode, 75, done.stderr)
                self.assertIn(str(path), done.stderr)
                self.assertEqual(done.stdout, "")
                self.assertFalse(work.exists())


if __name__ == "__main__":
    unittest.main()
