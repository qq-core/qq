"""Test that full-tree coverage uses and follows the measurement cohort."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from run import checks, ensure_coverage, read_coverage


class CoverageTest(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        (self.work / "runs").mkdir()
        self.info = {"vs_rg": True, "programs": dict.fromkeys(checks.REPO)}
        self.cohort = {"host": {"cpus": [12, 13]}, "prepared_sha256": "prepared"}
        self.expected = b"quiet.c\0" + b"1\nseen.c\0" + b"1\n"
        for mode in ("byte", "repo"):
            (self.work / f"{mode}-coverage.out").write_bytes(self.expected)

    def test_coverage_checks_nonmatching_files_at_selected_worker_count(self):
        def search(folder, exe, name, mode, case, query, expected, workers, **kwargs):
            output = b"./seen.c\0" + b"1\n" if name == "qq" and workers == 2 else self.expected
            checks.compare(output, expected, f"{name} workers={workers}")

        with patch.object(checks, "check_search", side_effect=search):
            with self.assertRaisesRegex(ValueError, "qq workers=2 disagrees.*quiet.c"):
                ensure_coverage(self.work, self.info, self.cohort, {"repo"})
        self.assertEqual(read_coverage(self.work, self.info, self.cohort), {})

    def test_resume_checks_only_new_tiers_and_binds_coverage_to_cohort(self):
        with patch.object(checks, "check_search") as search:
            for selected in ({"repo"}, {"repo"}, {"byte", "repo"}):
                ensure_coverage(self.work, self.info, self.cohort, selected)
        observed = [(call.args[2], call.args[3], call.args[7]) for call in search.call_args_list]
        self.assertEqual(observed, [(name, mode, 2) for mode in ("repo", "byte") for name in checks.REPO])
        result = read_coverage(self.work, self.info, self.cohort)
        self.assertEqual(result, {mode: dict(programs=list(checks.REPO), workers=2) for mode in ("byte", "repo")})
        with self.assertRaisesRegex(ValueError, "different measurement cohort"):
            read_coverage(self.work, self.info, {**self.cohort, "host": {"cpus": [14, 15]}})
