"""Check worker startup, input errors and redirected search output."""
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


@unittest.skipUnless(sys.platform == "linux" and QQ, "needs Linux and qq")
class WorkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.exe = Path(cls.enterClassContext(TemporaryDirectory())).resolve() / "search"
        subprocess.run([QQ, "build", "--release", "-o", cls.exe, HERE / "search.qq"], cwd=ROOT,
                       env=dict(os.environ, QQ_STD=str(ROOT / "std")), timeout=60, check=True)

    def test_skip_redirected_output_and_its_links(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            data = b"match\n"
            output = root / "out"
            (root / "input").write_bytes(data)
            output.write_bytes(data)
            os.link(output, root / "alias")
            for workers in ("1", "4"):
                cmd = [self.exe, workers, "fixed", "match"]
                pipe = subprocess.run(cmd, cwd=root, capture_output=True, timeout=10, check=True)
                self.assertCountEqual(pipe.stdout.splitlines(), [b"./input\0001", b"./out\0001", b"./alias\0001"])
                with output.open("ab") as stream:
                    subprocess.run(cmd, cwd=root, stdout=stream, timeout=10, check=True)
                self.assertEqual(output.read_bytes(), data + b"./input\0001\n")
                output.write_bytes(data)

    @unittest.skipUnless(STRACE, "needs strace")
    def test_close_error_discards_the_file_result(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            tree = root / "tree"
            tree.mkdir()
            source, trace = tree / "file", root / "trace"
            args = [STRACE, "-f", "-qq", "--kill-on-exit", "-o", trace, "-P", source,
                    "-e", "trace=close", "-e", "inject=close:error=EIO:when=1"]
            for mode, data in (("fixed", b"match\n"), ("regex", b"match\n\0")):
                with self.subTest(mode=mode):
                    source.write_bytes(data)
                    result = subprocess.run([*args, self.exe, "4", mode, "match"], cwd=tree,
                                            capture_output=True, timeout=10)
                    self.assertRegex(trace.read_text(), r"close\(\d+\)\s+= -1 EIO .*INJECTED")
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(result.stdout, b"")

    @unittest.skipUnless(STRACE, "needs strace")
    def test_caller_searches_only_after_peers_start(self):
        with TemporaryDirectory() as directory:
            work = Path(directory).resolve()
            tree = work / "tree"
            tree.mkdir()
            (tree / "file").write_bytes(b"match\n")
            exe, trace = self.exe, work / "trace"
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
