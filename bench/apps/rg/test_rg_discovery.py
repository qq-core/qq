"""Check that search tests coexist with the shared benchmark tests."""

from pathlib import Path
import subprocess
import sys
from unittest import TestCase


class DiscoveryTest(TestCase):
    def test_discovery_preserves_caller_import_paths(self):
        search = Path(__file__).resolve().parent
        bench = search.parents[1]
        script = """\
from importlib.util import find_spec
from pathlib import Path
import sys
from unittest import TestLoader

search, bench, *paths = sys.argv[1:]
sys.path[:0] = paths
expected = sys.path if bench in paths else [*sys.path, bench]
expected = expected[:]
import build
if sys.path != expected:
    raise RuntimeError("Search build changed the caller's import paths")
shared = find_spec("test_coverage")
if shared is None or Path(shared.origin) != Path(bench) / "test_coverage.py":
    raise RuntimeError("Search tests hide the shared coverage module")
loader = TestLoader()
suite = loader.discover(search, pattern="test*coverage.py")
if loader.errors or not suite.countTestCases():
    raise RuntimeError("Search coverage discovery failed: " + "\\n".join(loader.errors))
"""
        flags = ["-I", "-B"]
        if sys.flags.optimize:
            flags.append("-" + "O" * sys.flags.optimize)
        for paths in ((search,), (bench, search)):
            with self.subTest(paths=paths):
                result = subprocess.run([sys.executable, *flags, "-c", script, search, bench, *paths],
                                        capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
