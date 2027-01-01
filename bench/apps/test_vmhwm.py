"""Check process identity and cleanup for the separate Linux memory run."""

from io import BytesIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apps import flagship


class MemoryRunTest(unittest.TestCase):
    def test_delayed_observer_cannot_sample_a_reused_pid(self):
        observe = flagship._observe
        replacement = False

        def delayed(source, done):
            nonlocal replacement
            self.assertTrue(done.wait(5))
            replacement = True
            return observe(source, done)

        # After communicate reaps the child a new lookup can name another process.
        def status(path, mode):
            self.assertRegex(path, r"^/proc/[0-9]+/status$")
            return BytesIO(b"VmHWM:\t65536 kB\n" if replacement else b"")

        with patch.object(flagship, "open", status, create=True), patch.object(flagship, "_observe", delayed):
            result, peak = flagship.vmhwm([sys.executable, "-c", "print(7)"], cwd=None)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"7\n", b""))
        self.assertIsNone(peak)

    def test_failed_observer_start_stops_and_drains_the_child(self):
        with patch.object(flagship.subprocess, "Popen") as start, \
                patch.object(flagship, "open", return_value=BytesIO(), create=True) as status, \
                patch.object(flagship.ThreadPoolExecutor, "submit", side_effect=RuntimeError("no worker")):
            with self.assertRaisesRegex(RuntimeError, "no worker"):
                flagship.vmhwm(["program"], cwd=None)
        child = start.return_value.__enter__.return_value
        child.kill.assert_called_once_with()
        child.communicate.assert_called_once_with()
        self.assertTrue(status.return_value.closed)


if __name__ == "__main__":
    unittest.main()
