"""Reader and worker startup errors must leave the previous manifest intact."""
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
    @classmethod
    def setUpClass(cls):
        build = TemporaryDirectory()
        cls.addClassCleanup(build.cleanup)
        cls.exe = Path(build.name).resolve() / "hash"
        subprocess.run([QQ, "build", "--release", "-o", cls.exe, HERE / "hash.qq"], cwd=ROOT,
                       env=dict(os.environ, QQ_STD=str(ROOT / "std")), timeout=60, check=True)

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name).resolve()
        self.tree = self.work / "tree"
        self.tree.mkdir()
        for i in range(4):
            (self.tree / f"sample-{i}").write_bytes(bytes([i]))
        self.output = self.work / "manifest"
        self.trace = self.work / "trace"

    def test_input_close_failure_prevents_publication(self):
        # Select the input by path. A close count depends on the loader and the order of reads.
        args = [STRACE, "-f", "-qq", "--kill-on-exit", "-o", self.trace, "-P", self.tree / "sample-3",
                "-e", "trace=close", "-e", "inject=close:error=EIO:when=1"]
        expected = reference(self.tree)[0]
        for workers in ("1", "4"):
            with self.subTest(workers=workers):
                command = [self.exe, "tree", "manifest", workers, "--no-fsync"]
                self.output.write_bytes(b"previous")
                failed = subprocess.run([*args, *command], cwd=self.work, capture_output=True, timeout=10)
                self.assertIn("INJECTED", self.trace.read_text())
                self.assertEqual(failed.returncode, 1, failed.stderr)
                self.assertEqual(self.output.read_bytes(), b"previous")
                subprocess.run(command, cwd=self.work, check=True, timeout=10)
                self.assertEqual(self.output.read_bytes(), expected)

    def test_late_thread_failure_precedes_input_reads(self):
        args = [STRACE, "-f", "-qq", "--kill-on-exit", "-o", self.trace, "-e", "trace=clone,clone3,open,openat,openat2"]
        command = [self.exe, "tree", "manifest", "4", "--no-fsync"]
        subprocess.run([*args, *command], cwd=self.work, check=True, timeout=10)
        self.assertEqual(self.output.read_bytes(), reference(self.tree)[0])
        self.assertIn("sample-0", self.trace.read_text())
        self.output.write_bytes(b"previous")
        # Start one worker, then refuse the next launch.
        refuse = ["-e", "inject=clone,clone3:error=EAGAIN:when=2+"]
        failed = subprocess.run([*args, *refuse, *command], cwd=self.work, capture_output=True, timeout=10)
        self.assertEqual(failed.returncode, 1, failed.stderr)
        calls = self.trace.read_text()
        self.assertRegex(calls, r"clone3?(?:\(| resumed>).*\) += [1-9][0-9]*")
        self.assertIn("INJECTED", calls)
        self.assertEqual(self.output.read_bytes(), b"previous")
        self.assertNotIn("sample-", calls)


if __name__ == "__main__":
    unittest.main()
