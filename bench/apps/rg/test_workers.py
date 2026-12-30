"""A search must not publish matches from a partially started worker group."""
import os
from pathlib import Path
import re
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
    def test_caller_searches_only_after_peers_start(self):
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
            args = [STRACE, "-qq", "--kill-on-exit", "-o", trace, "-e", "trace=clone,clone3"]
            refuse = "inject=clone,clone3:error=EAGAIN"
            # One search worker runs on the caller, even when there are peers.
            launched = r"clone3?\(.*\) += [1-9][0-9]*"
            for workers in (1, 2):
                limit = [*args, "-e", f"{refuse}:when={workers}+"]
                result = subprocess.run([*limit, exe, str(workers), "fixed", "match"],
                                        cwd=tree, capture_output=True, check=True, timeout=10)
                self.assertEqual(result.stdout, control.stdout)
                calls = trace.read_text()
                self.assertNotIn("INJECTED", calls)
                self.assertEqual(len(re.findall(launched, calls)), workers - 1)
            # Let the first peer start, then refuse the next thread creation.
            failed = subprocess.run([*args, "-e", refuse + ":when=2+", *command],
                                    cwd=tree, capture_output=True, timeout=10)
            self.assertEqual(failed.returncode, 1, failed.stderr)
            calls = trace.read_text()
            self.assertRegex(calls, launched)
            self.assertIn("EAGAIN", calls)
            self.assertIn("INJECTED", calls)
            self.assertEqual(failed.stdout, b"")


if __name__ == "__main__":
    unittest.main()
