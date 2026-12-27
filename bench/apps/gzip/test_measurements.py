"""Check that gzip reports preserve the sample order and publish only complete data."""

from collections import Counter
from contextlib import redirect_stdout
import gzip
from hashlib import sha256
from io import StringIO
from itertools import permutations
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apps.gzip.measurements import compare, summarize, write_report
from apps.gzip.run import measurement_storage


class Measurements(unittest.TestCase):
    def test_report_contains_verified_rounds_and_distinct_memory_samples(self):
        names = ("qq", "gzip", "flate2")
        plain = b"sample\n" * 40
        archive = gzip.compress(plain, mtime=0)
        with TemporaryDirectory() as folder, redirect_stdout(StringIO()):
            root = Path(folder)
            jobs = {name: ([name], root / name, False) for name in names}
            for _, path, _ in jobs.values():
                path.write_bytes(archive)
            attempts = Counter()

            def execute(name, job, child_env, *, observe, atomic_stdout):
                attempts[name] += 1
                if observe:
                    self.assertEqual(attempts[name], 1)
                    return len(archive), None, 1024
                return len(archive), attempts[name] * 100, None

            with patch("apps.gzip.measurements.run_job", side_effect=execute):
                results = compare(jobs, 12, {}, sha256(plain).hexdigest(), len(plain), False)
            results["summary"] = summarize(results, jobs, len(plain), False)
            report = root / "report.json"
            write_report(report, results)
            result = json.loads(report.read_bytes())
        self.assertEqual(len(result["rounds"]), 12)
        self.assertEqual(set(row["program"] for row in result["warmup"]), set(names))
        self.assertTrue(all(row["vmhwm_kib"] == 1024 and "wall_ns" not in row for row in result["warmup"]))
        expected_pairs = Counter(dict.fromkeys(permutations(names, 2), 2))
        for start in (0, 6):
            block = [[row["program"] for row in r] for r in result["rounds"][start:start + 6]]
            self.assertEqual(Counter(pair for row in block for pair in zip(row, row[1:])), expected_pairs)
            for column in zip(*block):
                self.assertEqual(Counter(column), Counter(dict.fromkeys(names, 2)))
        for row in (s for r in result["rounds"] for s in r):
            self.assertGreater(row["wall_ns"], 0)
            self.assertNotIn("vmhwm_kib", row)
            self.assertEqual(row["output_sha256"], sha256(archive).hexdigest())
        self.assertEqual(result["summary"]["qq"]["median_wall_ns"], 750)
        self.assertEqual(result["summary"]["qq"]["q1_wall_ns"], 475)
        self.assertEqual(result["summary"]["qq"]["q3_wall_ns"], 1025)

    @unittest.skipUnless(sys.platform == "linux" and Path("/proc/self/mountinfo").is_file(),
                         "requires Linux mount metadata")
    def test_storage_distinguishes_the_timed_archive_from_corpus_and_output(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            corpus = root / "corpus"
            corpus.touch()
            archive = Path("/proc/self/status")
            mounts = measurement_storage(corpus, archive, root)
            for name, path in (("input", corpus), ("timed_input", archive), ("output", root)):
                device = path.stat().st_dev
                self.assertEqual(mounts[name]["device"], f"{os.major(device)}:{os.minor(device)}")
            self.assertEqual(mounts["input"], mounts["output"])
            self.assertNotEqual(mounts["input"]["mount_id"], mounts["timed_input"]["mount_id"])
            self.assertEqual(mounts["timed_input"]["filesystem"], "proc")

    def test_bad_archive_fails_before_returning_a_sample(self):
        plain = b"complete\n"
        archive = gzip.compress(plain, mtime=0) + b"trailing"
        with TemporaryDirectory() as folder:
            path = Path(folder) / "archive.gz"
            path.write_bytes(archive)
            with patch("apps.gzip.measurements.run_job", return_value=(len(archive), None, 1024)):
                with self.assertRaisesRegex(RuntimeError, "trailing gzip data"):
                    compare({"qq": (["qq"], path, False)}, 1, {}, sha256(plain).hexdigest(), len(plain), False)

    def test_report_publication_preserves_existing_report_and_cleans_sibling(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            previous = root / "previous.json"
            previous.write_bytes(b"previous")
            report = root / "report.json"
            report.symlink_to(previous)
            with self.assertRaises(FileExistsError):
                write_report(report, {"new": "report"})
            self.assertTrue(report.is_symlink())
            self.assertEqual(previous.read_bytes(), b"previous")
            self.assertEqual(sorted(path.name for path in root.iterdir()), ["previous.json", "report.json"])


if __name__ == "__main__":
    unittest.main()
