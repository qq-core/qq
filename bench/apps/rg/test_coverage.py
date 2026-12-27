"""Test that full-tree coverage uses and follows the measurement cohort."""

from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from run import BLOCK, TIERS, checks, ensure_coverage, order, read_coverage, read_prepared, report, write_rows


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

    def test_report_requires_coverage_for_every_selected_tier(self):
        pages = dict(page_size=4096, byte=100, repo=100)
        prepared = self.work / "prepared.json"
        prepared.write_text(json.dumps(dict(self.info, corpus={"cache_pages": pages})))
        _, prepared_sha256 = read_prepared(prepared)
        host = dict(self.cohort["host"], pagesize=4096)
        runtime = dict(settings_sha256="a" * 64, libraries={name: [] for name in ("sample", *checks.REPO)})
        cohort = dict(host=host, prepared_sha256=prepared_sha256, rounds=dict.fromkeys(TIERS, BLOCK),
                      runtime=runtime)
        runs = self.work / "runs"
        for mode in TIERS:
            rows = []
            for index in range(BLOCK):
                samples = [dict(name=name, ns=1000000, peak_kib=800, involuntary_switches=0,
                                input_blocks=0, pages=100, resident=100) for name in order(checks.REPO, index)]
                rows.append(dict(cohort=cohort, index=index, mode=mode, query="literal", cache="warm",
                                 samples=samples, vmhwm_kib=dict.fromkeys(checks.REPO, 900)))
            write_rows(runs / f"{mode}-literal-warm.jsonl", rows)

        both = Namespace(work=self.work, tier=None, query="literal", cache="warm")
        with patch("run.verify"), redirect_stdout(StringIO()):
            with self.assertRaisesRegex(ValueError, "Missing measured full-tree coverage for byte, repo"):
                report(both)
            byte = {"byte": dict(programs=list(checks.REPO), workers=2)}
            write_rows(runs / "coverage.json", [dict(cohort=cohort, tiers=byte)])
            with self.assertRaisesRegex(ValueError, "Missing measured full-tree coverage for repo"):
                report(both)
            combined = self.work / "summary-all-literal-warm.json"
            self.assertFalse(combined.exists())
            report(Namespace(work=self.work, tier="byte", query="literal", cache="warm"))
            coverage = {"repo": byte["byte"], **byte}
            write_rows(runs / "coverage.json", [dict(cohort=cohort, tiers=coverage)])
            report(both)
        summary = json.loads((self.work / "summary-byte-literal-warm.json").read_bytes())
        self.assertEqual(summary["full_tree_coverage"], byte)
        self.assertEqual(summary["cases"], ["byte-literal-warm"])
        summary = json.loads(combined.read_bytes())
        self.assertEqual(summary["full_tree_coverage"], coverage)
        self.assertEqual(list(summary["full_tree_coverage"]), list(TIERS))
