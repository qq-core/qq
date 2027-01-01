"""Test that saved search cases and coverage follow the measurement cohort."""

from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from run import BLOCK, TIERS, checks, ensure_coverage, main, measure, order, read_coverage, read_manifest
from run import report, write_rows

PAGES = dict(page_size=4096, full=100, byte=100, repo=100)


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

    def test_mismatch_keeps_newlines_in_paths(self):
        expected = b"a\nx\x001\nb\ny\x002\n"
        output = b"./a\ny\x002\n./b\nx\x001\n"
        with self.assertRaises(ValueError) as error:
            checks.compare(output, expected, "fixed")
        for path in (b"a\nx", b"b\ny", b"a\ny", b"b\nx"):
            self.assertIn(repr(path), str(error.exception))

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

    def saved_rounds(self, cohort, mode, count, programs=checks.REPO):
        rows = []
        for index in range(count):
            samples = [dict(name=name, ns=1000000, peak_kib=800, involuntary_switches=0,
                            input_blocks=0, pages=100, resident=100) for name in order(programs, index)]
            row = dict(cohort=cohort, index=index, mode=mode, query="literal", cache="warm", samples=samples)
            if index == 0:
                row["vmhwm_kib"] = dict.fromkeys(programs, 900)
            rows.append(row)
        return rows

    def test_resume_rejects_oversized_unselected_case(self):
        prepared = self.work / "prepared.json"
        prepared.write_text(json.dumps(dict(self.info, corpus={"cache_pages": PAGES})))
        _, prepared_sha256 = read_manifest(prepared)
        host = dict(self.cohort["host"], pagesize=4096)
        cohort = dict(host=host, prepared_sha256=prepared_sha256, rounds=dict.fromkeys(TIERS, BLOCK), runtime={})
        case = self.work / "runs/byte-literal-warm.jsonl"
        write_rows(case, self.saved_rounds(cohort, "byte", BLOCK + 1))
        args = Namespace(work=self.work, cpus="12,13", blocks=1, batch=1, tier="repo", query="literal", cache="warm")
        with (patch("run.os.sched_getaffinity", return_value={12, 13}), patch("run.os.sched_setaffinity"),
              patch.dict("run.os.environ"), patch("run.host", return_value=host), patch("run.verify"),
              patch("run.runtime_identity", return_value={}),
              patch("run.ensure_coverage", side_effect=AssertionError("resume reached coverage")) as coverage):
            with self.assertRaisesRegex(ValueError, "Too many saved rounds"):
                measure(args)
            coverage.assert_not_called()

    def test_saved_cohort_rejects_duplicate_fields(self):
        from run import read_rounds

        (self.work / "prepared.json").write_text(json.dumps(dict(self.info, corpus={"cache_pages": PAGES})))
        _, prepared_sha256 = read_manifest(self.work / "prepared.json")
        host = dict(self.cohort["host"], pagesize=4096)
        cohort = dict(host=host, prepared_sha256=prepared_sha256, rounds=dict.fromkeys(TIERS, BLOCK), runtime={})
        rows = self.saved_rounds(cohort, "repo", BLOCK)
        case = self.work / "runs/repo-literal-warm.jsonl"
        write_rows(case, rows)
        original = case.read_text()
        case.write_text(original.replace('"ns": 1000000', '"ns": 5000000, "ns": 1000000', 1))
        coverage = {"repo": dict(programs=list(checks.REPO), workers=2)}
        manifest = self.work / "runs/coverage.json"
        write_rows(manifest, [dict(cohort=cohort, tiers=coverage)])
        manifest.write_text(manifest.read_text().replace('"workers": 2', '"workers": 1, "workers": 2'))

        args = Namespace(work=self.work, tier="repo", query="literal", cache="warm")
        with self.subTest(reader="rounds"), self.assertRaisesRegex(ValueError, "duplicate JSON field"):
            read_rounds(case, cohort, checks.REPO, PAGES)
        with self.subTest(reader="coverage"), self.assertRaisesRegex(ValueError, "duplicate JSON field"):
            read_coverage(self.work, self.info, cohort)
        with (self.subTest(reader="report"), patch("run.verify"), patch("run.check_runtime"),
              patch("run.read_coverage", return_value=coverage), patch("run.read_rounds", return_value=rows),
              redirect_stdout(StringIO()), self.assertRaisesRegex(ValueError, "duplicate JSON field")):
            report(args)

    def measured_cohort(self):
        prepared = self.work / "prepared.json"
        prepared.write_text(json.dumps(dict(self.info, corpus={"cache_pages": PAGES})))
        _, prepared_sha256 = read_manifest(prepared)
        host = dict(self.cohort["host"], pagesize=4096)
        runtime = dict(settings_sha256="a" * 64, libraries={name: [] for name in ("sample", *checks.REPO)})
        return dict(host=host, prepared_sha256=prepared_sha256, rounds=dict.fromkeys(TIERS, BLOCK), runtime=runtime)

    def test_report_rounds_equal_spreads_only_for_display(self):
        cohort = self.measured_cohort()
        rows = self.saved_rounds(cohort, "repo", BLOCK)
        # A two-nanosecond shift changes neither the median nor the interquartile range.
        for i, row in enumerate(rows):
            for sample in row["samples"]:
                low = 99_952_500 if sample["name"] == "qq" else 99_952_498
                sample["ns"] = low if i < 5 else 100_005_000 if i < 9 else low + 105_000
        runs = self.work / "runs"
        write_rows(runs / "repo-literal-warm.jsonl", rows)
        coverage = {"repo": dict(programs=list(checks.REPO), workers=2)}
        write_rows(runs / "coverage.json", [dict(cohort=cohort, tiers=coverage)])
        with patch("run.verify"), redirect_stdout(StringIO()) as output:
            report(Namespace(work=self.work, tier="repo", query="literal", cache="warm"))
        summary = json.loads((self.work / "summary-repo-literal-warm.json").read_bytes())
        pairs = [(row["median_ms"], row["iqr_ms"]) for row in summary["results"]]
        self.assertEqual(pairs, [(100.005, 0.105)] * 2)
        self.assertEqual(" ".join(output.getvalue().split()).count("100.00 ms IQR 0.10"), 2)

    def test_report_keeps_previous_summary_if_replay_inputs_change(self):
        cohort = self.measured_cohort()
        runs = self.work / "runs"
        rounds = runs / "repo-literal-warm.jsonl"
        coverage = runs / "coverage.json"
        write_rows(rounds, self.saved_rounds(cohort, "repo", BLOCK))
        write_rows(coverage, [dict(cohort=cohort, tiers={"repo": dict(programs=list(checks.REPO), workers=2)})])
        args = Namespace(work=self.work, tier="repo", query="literal", cache="warm")
        summary = self.work / "summary-repo-literal-warm.json"
        summary.write_bytes(b"previous\n")
        before = set(self.work.iterdir())
        encode = json.dumps
        for path in (self.work / "prepared.json", coverage, rounds):
            def change_input(value, **kwargs):
                text = encode(value, **kwargs)
                if isinstance(value, dict) and "results" in value:
                    path.write_bytes(b"{}\n")
                return text

            with self.subTest(path=path.name), patch("run.verify"), redirect_stdout(StringIO()) as output:
                original = path.read_bytes()
                try:
                    with patch.object(json, "dumps", change_input), self.assertRaisesRegex(ValueError, path.name):
                        report(args)
                    self.assertEqual(output.getvalue(), "")
                    self.assertEqual(summary.read_bytes(), b"previous\n")
                    self.assertEqual(set(self.work.iterdir()), before)
                finally:
                    path.write_bytes(original)

    def test_report_checks_cohort_types_in_every_round_and_coverage(self):
        cohort = self.measured_cohort()
        cohort["host"]["cpus"] = [0, 1]
        runs = self.work / "runs"
        args = Namespace(work=self.work, tier="repo", query="literal", cache="warm")
        coverage = {"repo": dict(programs=list(checks.REPO), workers=2)}

        def replay(first, last, covered):
            rows = self.saved_rounds(first, "repo", BLOCK)
            rows[-1]["cohort"] = last
            write_rows(runs / "repo-literal-warm.jsonl", rows)
            write_rows(runs / "coverage.json", [dict(cohort=covered, tiers=coverage)])
            report(args)

        other = dict(cohort, host=dict(cohort["host"], cpus=[False, 1]))
        with patch("run.verify"), redirect_stdout(StringIO()):
            replay(cohort, cohort, dict(reversed(cohort.items())))
            with self.assertRaisesRegex(ValueError, "Inconsistent measurement"):
                replay(cohort, other, cohort)
            with self.assertRaisesRegex(ValueError, "different measurement cohort"):
                replay(cohort, cohort, other)
            for bad in (dict(cohort, host=dict(cohort["host"], pagesize=4096.0)),
                        dict(cohort, rounds=dict(cohort["rounds"], repo=float(BLOCK)))):
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Incompatible measurements"):
                    replay(bad, bad, bad)

    def test_report_requires_coverage_for_every_selected_tier(self):
        cohort = self.measured_cohort()
        runs = self.work / "runs"
        for mode in TIERS:
            write_rows(runs / f"{mode}-literal-warm.jsonl", self.saved_rounds(cohort, mode, BLOCK))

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
            combined.write_bytes(b"earlier summary")
            before = set(self.work.iterdir())
            with patch.object(Path, "replace", side_effect=OSError("publish failed")):
                with self.assertRaisesRegex(OSError, "publish failed"):
                    report(both)
            self.assertEqual(combined.read_bytes(), b"earlier summary")
            self.assertEqual(set(self.work.iterdir()), before)
            report(both)
        summary = json.loads((self.work / "summary-byte-literal-warm.json").read_bytes())
        self.assertEqual(summary["full_tree_coverage"], byte)
        self.assertEqual(summary["cases"], ["byte-literal-warm"])
        summary = json.loads(combined.read_bytes())
        self.assertEqual(summary["full_tree_coverage"], coverage)
        self.assertEqual(list(summary["full_tree_coverage"]), list(TIERS))
        self.assertEqual(summary["comparisons"], {"byte": "ripgrep", "repo": "ripgrep"})

    def test_prepare_defaults_to_ripgrep_and_keeps_local_references_explicit(self):
        with patch("run.prepare") as prepare:
            for options, vs_rg in (([], True), (["--vs-rg"], True), (["--local-references"], False)):
                with self.subTest(options=options), patch("sys.argv", ["run.py", "prepare", str(self.work), *options]):
                    main()
                    self.assertIs(prepare.call_args.args[0].vs_rg, vs_rg)

    def test_report_labels_local_and_ripgrep_tiers_separately(self):
        prepared = self.work / "prepared.json"
        prepared.write_text(json.dumps(dict(self.info, vs_rg=False, programs=dict.fromkeys(checks.BYTE),
                                           corpus={"cache_pages": PAGES})))
        _, prepared_sha256 = read_manifest(prepared)
        host = dict(self.cohort["host"], pagesize=4096, clock_ticks=100, siblings=["12", "13"])
        cohort = dict(host=host, prepared_sha256=prepared_sha256, rounds=dict.fromkeys(TIERS, BLOCK), runtime={})
        runs = self.work / "runs"
        for mode, names in TIERS.items():
            write_rows(runs / f"{mode}-literal-warm.jsonl", self.saved_rounds(cohort, mode, BLOCK, names))
        coverage = {mode: dict(programs=list(names), workers=2) for mode, names in TIERS.items()}
        write_rows(runs / "coverage.json", [dict(cohort=cohort, tiers=coverage)])
        args = Namespace(work=self.work, tier=None, query="literal", cache="warm")
        with patch("run.verify"), patch("run.check_runtime"), redirect_stdout(StringIO()) as output:
            report(args, require_isolation=True)
        self.assertIn("The byte tier is diagnostic.", output.getvalue())
        summary = json.loads((self.work / "summary-all-literal-warm.json").read_bytes())
        self.assertEqual(summary["comparisons"], {"byte": "local-references", "repo": "ripgrep"})
        self.assertEqual(output.getvalue().count("  diagnostic\n"), len(checks.BYTE))
        self.assertEqual([(r["tier"], r["diagnostic"]) for r in summary["results"]],
                         [("byte", True)] * len(checks.BYTE) + [("repo", False)] * len(checks.REPO))
