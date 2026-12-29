"""A partial worker group must leave the inputs and the previous manifest alone."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from fixtures import reference

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
STRACE = shutil.which("strace")
QQ = shutil.which(os.environ.get("QQ_BIN", str(ROOT / "bin/qq")))


@unittest.skipUnless(sys.platform == "linux" and STRACE and QQ, "needs Linux, strace and qq")
class WorkerStartupTest(unittest.TestCase):
    def test_late_thread_failure_precedes_input_reads(self):
        with TemporaryDirectory() as directory:
            work = Path(directory).resolve()
            tree, output = work / "tree", work / "manifest"
            tree.mkdir()
            for i in range(4):
                (tree / f"sample-{i}").write_bytes(bytes([i]))
            exe, trace = work / "hash", work / "trace"
            subprocess.run([QQ, "build", "--release", "-o", exe, HERE / "hash.qq"], cwd=ROOT,
                           env=dict(os.environ, QQ_STD=str(ROOT / "std")), timeout=60, check=True)
            args = [STRACE, "-f", "-qq", "--kill-on-exit", "-o", trace, "-e", "trace=clone,clone3,open,openat,openat2"]
            command = [exe, "tree", "manifest", "4", "--no-fsync"]
            subprocess.run([*args, *command], cwd=work, check=True, timeout=10)
            self.assertEqual(output.read_bytes(), reference(tree)[0])
            self.assertIn("sample-0", trace.read_text())
            output.write_bytes(b"previous")
            # Start one worker, then refuse the next launch.
            refuse = ["-e", "inject=clone,clone3:error=EAGAIN:when=2+"]
            failed = subprocess.run([*args, *refuse, *command], cwd=work, capture_output=True, timeout=10)
            self.assertEqual(failed.returncode, 1, failed.stderr)
            calls = trace.read_text()
            self.assertRegex(calls, r"clone3?(?:\(| resumed>).*\) += [1-9][0-9]*")
            self.assertIn("INJECTED", calls)
            self.assertEqual(output.read_bytes(), b"previous")
            self.assertNotIn("sample-", calls)


if __name__ == "__main__":
    unittest.main()
