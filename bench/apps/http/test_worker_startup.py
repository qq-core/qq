"""Check HTTP startup failures before announcing the listening port."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
STRACE = shutil.which("strace")
QQ = shutil.which(os.environ.get("QQ_BIN", str(ROOT / "bin/qq")))


@unittest.skipUnless(sys.platform == "linux" and STRACE and QQ, "needs Linux, strace and qq")
class WorkerStartupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.work = Path(directory.name).resolve()
        cls.exe = cls.work / "http"
        subprocess.run([QQ, "build", "--release", "-o", cls.exe, HERE / "http.qq"], cwd=ROOT,
                       env=dict(os.environ, QQ_STD=str(ROOT / "std")), timeout=60, check=True)

    def failed_start(self, calls, inject, *args):
        trace = self.work / "trace"
        command = [STRACE, "-qq", "--kill-on-exit", "-o", trace, "-e", f"trace={calls}",
                   "-e", f"inject={calls}:error={inject}", self.exe, *args]
        failed = subprocess.run(command, cwd=self.work, capture_output=True, timeout=10)
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertEqual(failed.stdout, b"")
        return trace.read_text()

    def test_extra_argument_rejected_before_bind(self):
        # An ignored argument would leave the server running. Fail bind if it gets that far.
        calls = self.failed_start("bind", "EADDRINUSE", "1", "2")
        self.assertNotIn("bind(", calls)

    def test_late_thread_failure_joins_started_workers(self):
        # A worker already waiting for clients would block scope cleanup after the next launch fails.
        calls = self.failed_start("clone,clone3", "EAGAIN:when=2+", "4")
        self.assertRegex(calls, r"clone3?\(.*\) += [1-9][0-9]*")
        self.assertRegex(calls, r"EAGAIN .*\(INJECTED\)")


if __name__ == "__main__":
    unittest.main()
