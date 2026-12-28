import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPORTS = Path(__file__).resolve().parent / "reports" / "reports.py"


class ReportsTest(unittest.TestCase):
    def test_routes_keep_their_bytes_and_sort_in_byte_order(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reports"
            path.write_bytes(
                b"/\xff\t503\t3\t20\n/caf\xc3\xa9\t200\t11\t10\n"
                b"/\xff\t200\t9\t5\n/\xc0\t500\t2\t8"
            )
            result = subprocess.run([sys.executable, "-B", REPORTS, path], capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout,
            b"/caf\xc3\xa9\t1\t0\t11\t10\t10\t10\n"
            b"/\xc0\t1\t1\t2\t8\t8\t8\n"
            b"/\xff\t2\t1\t12\t5\t20\t20\n",
        )
