"""A search must not publish matches from a partially started worker group."""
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
    def test_late_thread_failure_precedes_search(self):
        with TemporaryDirectory() as directory:
            work = Path(directory).resolve()
            tree = work / "tree"
            tree.mkdir()
            (tree / "file").write_bytes(b"match\n")
            exe, trace = work / "search", work / "trace"
            subprocess.run([QQ, "build", "--release", "-o", exe, HERE / "search.qq"], cwd=ROOT,
                           env=dict(os.environ, QQ_STD=str(ROOT / "std")), timeout=60, check=True)
            command = [exe, "4", "fixed", "match"]
            control = subprocess.run(command, cwd=tree, capture_output=True, check=True, timeout=10)
            self.assertEqual(control.stdout, b"./file\0001\n")
            # Let the first worker start, then refuse the next thread creation.
            args = [STRACE, "-qq", "--kill-on-exit", "-o", trace, "-e", "trace=clone,clone3",
                    "-e", "inject=clone,clone3:error=EAGAIN:when=2+"]
            failed = subprocess.run([*args, *command], cwd=tree, capture_output=True, timeout=10)
            self.assertEqual(failed.returncode, 1, failed.stderr)
            calls = trace.read_text()
            self.assertRegex(calls, r"clone3?\(.*\) += [1-9][0-9]*")
            self.assertIn("EAGAIN", calls)
            self.assertIn("INJECTED", calls)
            self.assertEqual(failed.stdout, b"")


if __name__ == "__main__":
    unittest.main()
