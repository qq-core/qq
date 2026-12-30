"""A partial HTTP worker group must exit before announcing the listening port."""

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
    def test_late_thread_failure_joins_started_workers(self):
        with TemporaryDirectory() as directory:
            work = Path(directory).resolve()
            exe, trace = work / "http", work / "trace"
            subprocess.run([QQ, "build", "--release", "-o", exe, HERE / "http.qq"], cwd=ROOT,
                           env=dict(os.environ, QQ_STD=str(ROOT / "std")), timeout=60, check=True)
            # A worker already waiting for clients would block scope cleanup after the next launch fails.
            args = [STRACE, "-qq", "--kill-on-exit", "-o", trace, "-e", "trace=clone,clone3",
                    "-e", "inject=clone,clone3:error=EAGAIN:when=2+", exe, "4"]
            failed = subprocess.run(args, cwd=work, capture_output=True, timeout=10)
            calls = trace.read_text()
            self.assertRegex(calls, r"clone3?\(.*\) += [1-9][0-9]*")
            self.assertRegex(calls, r"EAGAIN .*\(INJECTED\)")
            self.assertEqual(failed.returncode, 1, failed.stderr)
            self.assertEqual(failed.stdout, b"")


if __name__ == "__main__":
    unittest.main()
