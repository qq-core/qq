"""Check gzip timing brackets and replay admission from saved observations."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apps.gzip import isolation, measurements, run
from apps.gzip.commands import inline_stage
from apps.gzip.report import replay
from apps.gzip.test_report import NATIVE_AND_FLATE2, recorded

NS = 1_000_000_000


def record_runtime(data):
    data["sha256"]["runtime"] = "d" * 64
    data["runtime"] = dict(libraries={name: [] for name in data["programs"]}, settings_sha256="b" * 64)


def attach(report, activity=None, siblings=True):
    record_runtime(report)
    activity = {} if activity is None else activity
    topology = dict(cpus=[12], siblings=["12,28" if siblings else "12"], clock_ticks=100)
    report["host"] = dict(affinity=[12], sibling_topology=topology)
    report["sha256"].update(dict.fromkeys(isolation.SOURCE_FILES, "a" * 64))
    point, busy, runtime = 0, 0, 0
    for number, row in enumerate(report["rounds"]):
        for sample in row:
            sample["wall_ns"] = NS
            name = sample["program"]
            if siblings:
                extra_busy, extra_runtime = activity.get((number, name), (0, 0))
                counts = [busy, runtime, busy + extra_busy, runtime + extra_runtime]
                points = [point, point + 1, point + 2, point + NS + 2, point + NS + 3, point + NS + 4]
                sample[isolation.EVIDENCE] = dict(window_ns=points, counters={"28": counts})
                point = points[-1]
                busy, runtime = counts[2:]
    save_verdict(report)


def save_verdict(report):
    verdict = isolation.assess(report, report["host"])
    report[isolation.VERDICT] = verdict
    report["summary"] = None
    if isolation.qualified(verdict) and report["balanced"]:
        report["summary"] = measurements.summary_rows(report, report["programs"], report["input"]["bytes"])


def fixture():
    report = recorded(schema=2, arms=NATIVE_AND_FLATE2)
    for sample in report["warmup"]:
        sample["vmhwm_kib"] = 1024
        report["summary"][sample["program"]]["vmhwm_kib"] = 1024
    return report


def record_current_inputs(data):
    data["sha256"]["commands"] = "e" * 64
    data["programs"]["qq"]["argv"][0] = data["qq"]["argv"][6]
    data["output_umask"] = "0077"
    for row in [data["warmup"], *data["rounds"]]:
        for sample in row:
            sample["output_mode"] = "0600"
    for row in data["rounds"]:
        for sample in row:
            sample["ru_inblock"] = 0


class GzipIsolation(unittest.TestCase):
    def test_decode_needs_both_archive_fields_since_schema_four(self):
        data = fixture()
        attach(data)
        record_current_inputs(data)
        data["schema"] = 4
        timed = data["timed_input"]
        with self.assertRaisesRegex(ValueError, "encoder mismatch"):
            replay(data)
        timed["encoder_argv"] = None
        with self.assertRaisesRegex(ValueError, "member count"):
            replay(data)
        timed["members"] = 2
        replay(data, require_isolation=True)
        del timed["encoder_argv"]
        with self.assertRaisesRegex(ValueError, "encoder mismatch"):
            replay(data)

    def test_linux_report_requires_publication_modes_even_if_the_entire_record_is_absent(self):
        data = fixture()
        attach(data)
        data["schema"] = 3
        record_current_inputs(data)
        replay(data, require_isolation=True)
        del data["output_umask"]
        for row in [data["warmup"], *data["rounds"]]:
            for sample in row:
                del sample["output_mode"]
        with self.assertRaisesRegex(ValueError, "output umask"):
            replay(data, require_isolation=True)

    def test_missing_command_digest_cannot_turn_a_current_run_into_an_archived_copy(self):
        data = fixture()
        attach(data)
        data["schema"] = 3
        record_current_inputs(data)
        data["programs"]["qq"]["argv"][0] = "/other/qq-gzip"
        del data["sha256"]["commands"]
        with self.assertRaisesRegex(ValueError, "command identity"):
            replay(data, require_isolation=True)

    def test_missing_memory_withholds_the_whole_isolated_comparison(self):
        report = fixture()
        sample = report["warmup"][-1]
        sample["vmhwm_kib"] = None
        attach(report, siblings=False)
        with self.assertRaisesRegex(ValueError, "Missing isolated VmHWM"):
            replay(report, require_isolation=True)
        # Older captures could include a summary. Check it even when it cannot be displayed.
        result = replay(report)
        self.assertIn(sample["program"], result["diagnostic"])
        self.assertIsNone(result["summary"])
        report["summary"][sample["program"]]["vmhwm_kib"] = 1024
        with self.assertRaisesRegex(ValueError, "summary"):
            replay(report)
        report["summary"] = None
        self.assertEqual(replay(report), result)

    def test_runtime_is_required_by_its_source_digest_or_the_linux_schema(self):
        data = fixture()
        attach(data)
        del data["runtime"]
        with self.subTest(schema=2), self.assertRaisesRegex(ValueError, "runtime"):
            replay(data, require_isolation=True)
        # Older reports can predate runtime capture entirely.
        del data["sha256"]["runtime"]
        replay(data, require_isolation=True)
        data["schema"] = 3
        record_current_inputs(data)
        with self.subTest(schema=3), self.assertRaisesRegex(ValueError, "runtime"):
            replay(data, require_isolation=True)

    def test_input_blocks_apply_to_the_whole_series_and_only_to_timed_jobs(self):
        for strict in (False, True):
            data = fixture()
            if strict:
                attach(data)
            else:
                record_runtime(data)
            wanted = replay(data)["summary"]
            record_current_inputs(data)
            with self.assertRaisesRegex(ValueError, "legacy"):
                replay(data)
            data["schema"] = 3
            self.assertEqual(replay(data, require_isolation=strict)["summary"], wanted)
            last = data["rounds"][-1][-1]
            last["ru_inblock"] = 8
            with self.assertRaisesRegex(ValueError, "summary"):
                replay(data)
            data["summary"] = None
            result = replay(data)
            self.assertIn(last["program"], result["diagnostic"])
            self.assertIsNone(result["summary"])
            with self.assertRaisesRegex(ValueError, "8 input blocks"):
                replay(data, require_isolation=True)
            # A dirty sample cannot hide invalid evidence elsewhere in the run.
            data["rounds"][0][0]["ru_inblock"] = 8
            for bad in (None, False, 0.0, -1, 1 << 63):
                last["ru_inblock"] = bad
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "input blocks"):
                    replay(data)
            del last["ru_inblock"]
            with self.assertRaisesRegex(ValueError, "input blocks"):
                replay(data)
            last["ru_inblock"] = 0
            data["warmup"][0]["ru_inblock"] = 0
            with self.assertRaisesRegex(ValueError, "memory samples"):
                replay(data)

    def test_vmhwm_uses_the_measured_page_size(self):
        for page, peak in ((4096, 1), (16384, 4), (65536, 16), (0, 64), (3072, 12), (4096.0, 4)):
            with self.subTest(page=page, peak=peak):
                report = fixture()
                report["warmup"][0]["vmhwm_kib"] = peak
                attach(report)
                report["host"]["pagesize"] = page
                with self.assertRaisesRegex(ValueError, "VmHWM"):
                    replay(report, require_isolation=True)
        report = fixture()
        report["warmup"][0]["vmhwm_kib"] = 16
        attach(report)
        report["host"]["pagesize"] = 16384
        self.assertEqual(replay(report, require_isolation=True)["summary"], report["summary"])

    def test_isolated_comparisons_require_atomic_output(self):
        for operation in ("compress", "decompress"):
            with self.subTest(operation=operation):
                data = recorded(operation, schema=2, arms=("python-zlib",))
                self.assertEqual(replay(data)["summary"], data["summary"])
                for sample in data["warmup"]:
                    sample["vmhwm_kib"] = 1024
                attach(data)
                with self.assertRaisesRegex(ValueError, "publication settings"):
                    replay(data, require_isolation=True)
                current = recorded(operation, schema=2, arms=("python-zlib",))
                current["schema"] = 3
                record_runtime(current)
                record_current_inputs(current)
                with self.assertRaisesRegex(ValueError, "publication settings"):
                    replay(current)
                data["atomic_inline"] = data["atomic_gnu"] = True
                job = data["programs"]["python-zlib"]
                job["argv"][-1] = str(inline_stage(Path(job["output"])))
                self.assertEqual(replay(data, require_isolation=True)["summary"], data["summary"])

    def test_exact_limits_and_actual_per_program_admission(self):
        report = fixture()
        activity = {(0, "qq"): (5, 50_000_000), **{(n, "qq"): (1, 10_000_000) for n in range(1, 8)}}
        attach(report, activity)
        result = replay(report, require_isolation=True)
        self.assertEqual(result[isolation.VERDICT]["status"], "qualified")
        self.assertEqual(result["summary"], report["summary"])
        for activity in ({(0, "qq"): (6, 0)}, {(0, "qq"): (0, 50_000_001)},
                         {(n, "qq"): (2, 0) for n in range(12)},
                         {(n, "qq"): (0, 20_000_000) for n in range(12)}):
            with self.subTest(activity=activity):
                attach(report, activity)
                diagnostic = replay(report)
                self.assertIsNone(diagnostic["summary"])
                failure = diagnostic[isolation.VERDICT]
                self.assertTrue(failure["samples_over_limit"] or failure["programs_over_limit"])
                if len(activity) == 12:
                    self.assertEqual(failure["programs_over_limit"], {"qq": [28]})
                    self.assertFalse(failure["samples_over_limit"])
                with self.assertRaisesRegex(ValueError, "sibling CPU counter checks") as strict:
                    replay(report, require_isolation=True)
                self.assertEqual(diagnostic["diagnostic"], str(strict.exception))
                report["summary"] = measurements.summary_rows(report, report["programs"], report["input"]["bytes"])
                with self.assertRaisesRegex(ValueError, "summary differs"):
                    replay(report)

    def test_replay_distinguishes_saved_json_types(self):
        report = fixture()
        attach(report)
        verdict, summary = report[isolation.VERDICT], report["summary"]["qq"]
        for values in (dict(program_percent=True), dict(siblings=[28.0])):
            with self.subTest(values=values), patch.dict(verdict, values):
                with self.assertRaisesRegex(ValueError, "isolation verdict"):
                    replay(report, require_isolation=True)
        for values in (dict(output_bytes=float(summary["output_bytes"])), dict(median_wall_ns=NS)):
            with self.subTest(values=values), patch.dict(summary, values):
                with self.assertRaisesRegex(ValueError, "summary differs"):
                    replay(report, require_isolation=True)

    def test_legacy_and_no_sibling_paths_are_distinct_from_missing_observations(self):
        report = fixture()
        self.assertIsNotNone(replay(report)["summary"])
        with self.assertRaisesRegex(ValueError, "No saved gzip sibling observations"):
            replay(report, require_isolation=True)
        attach(report)
        sample = report["rounds"][1][0]
        sample[isolation.EVIDENCE] = None
        save_verdict(report)
        self.assertEqual(replay(report)[isolation.VERDICT]["unavailable_samples"],
                         [dict(round=2, program=sample["program"])])
        with self.assertRaisesRegex(ValueError, "unavailable"):
            replay(report, require_isolation=True)
        del sample[isolation.EVIDENCE]
        with self.assertRaisesRegex(ValueError, "coverage"):
            replay(report)
        report = fixture()
        attach(report, siblings=False)
        self.assertEqual(replay(report, require_isolation=True)[isolation.VERDICT]["siblings"], [])
        report["warmup"][0][isolation.EVIDENCE] = None
        with self.assertRaisesRegex(ValueError, "memory samples"):
            replay(report)

    def test_saved_observations_validate_boundaries_and_topology(self):
        for change, message in (
            ("elapsed", "bracket the sample"), ("window", "overlap between samples"),
            ("busy", "decreased between samples"), ("runtime", "decreased between samples"),
            ("topology", "Invalid saved gzip sibling topology"), ("verdict", "verdict or source identity"),
        ):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, message):
                report = fixture()
                attach(report, {(0, name): (1, 1) for name in report["programs"]})
                report["rounds"][0][-1][isolation.EVIDENCE] = None
                next_sample = report["rounds"][1][0]
                evidence = next_sample[isolation.EVIDENCE]
                if change == "elapsed":
                    next_sample["wall_ns"] -= 1
                elif change == "window":
                    end = report["rounds"][0][-2][isolation.EVIDENCE]["window_ns"][-1]
                    evidence["window_ns"][0] = end - 1
                elif change in ("busy", "runtime"):
                    evidence["counters"]["28"][int(change == "runtime")] = 0
                elif change == "topology":
                    report["host"]["affinity"] = [13]
                else:
                    save_verdict(report)
                    report[isolation.VERDICT]["status"] = "qualified"
                replay(report)

    def test_memory_and_timing_jobs_stop_at_the_first_cpu_change(self):
        topology = dict(cpus=[12], siblings=["12"], clock_ticks=100)
        host = dict(affinity=[12], governors=["performance"], sibling_topology=topology)
        with TemporaryDirectory() as folder, redirect_stdout(StringIO()):
            output = Path(folder) / "decoded"
            output.write_bytes(b"plain")
            output.chmod(0o600)
            jobs = {"qq": (["qq"], output, False)}
            # The recorded CPU has no sibling counters to sample.
            for edge, reason in enumerate(("affinity", "topology", "governors", "affinity")):
                masks = [[12]] * 4
                policies = ["performance"] * 4
                layouts = [(topology, [])] * 4
                if reason == "affinity":
                    masks[edge] = [12, 13]
                elif reason == "governors":
                    policies[edge] = "powersave"
                else:
                    layouts[edge] = (dict(topology, siblings=["12,28"]), [28])
                with (self.subTest(edge=edge), patch.object(isolation, "affinity", side_effect=masks),
                      patch.object(isolation, "cpu_file", side_effect=policies),
                      patch.object(isolation, "read_topology", side_effect=layouts),
                      patch.object(measurements, "run_job", return_value=(5, dict(wall_ns=10), 1024)) as job):
                    with self.assertRaisesRegex(RuntimeError, reason):
                        measurements.compare(jobs, 1, {}, run.digest(output), 5, True, host=host)
                    self.assertEqual([call.kwargs["observe"] for call in job.call_args_list],
                                     [True, False][:(edge + 1) // 2])

    def test_counter_io_is_outside_timing_and_after_stdout_publication(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "gzip.gz"
            seen = []

            def snapshot(cpus):
                self.assertEqual(cpus, [28])
                published = output.is_file()
                seen.append(published)
                return (21, 22, {28: [5, 6]}) if published else (1, 2, {28: [3, 4]})

            def child(cmd, *, stdout, **kwargs):
                stdout.write(b"sample bytes")
                self.assertFalse(output.exists())
                return type("Result", (), {"returncode": 0})()

            job = (["gzip"], output, True)
            with (patch.object(measurements.subprocess, "run", side_effect=child),
                  patch.object(isolation, "REPORT_SCHEMA", 3),
                  patch.object(isolation, "child_blocks", side_effect=[32, 48]),
                  patch.object(isolation.sibling_snapshot, "snapshot", side_effect=snapshot),
                  patch.object(isolation, "monotonic_ns", side_effect=[5, 20])):
                size, record, peak = measurements.run_job("gzip", job, {}, atomic_stdout=True, siblings=[28])
            self.assertEqual(seen, [False, True])
            self.assertEqual((size, peak), (len(b"sample bytes"), None))
            self.assertEqual(record, dict(wall_ns=15, ru_inblock=16, sibling_counters=dict(
                window_ns=[1, 2, 5, 20, 21, 22], counters={"28": [3, 4, 5, 6]})))
            with (patch.object(measurements.subprocess, "run", side_effect=child),
                  patch.object(isolation, "REPORT_SCHEMA", 2),
                  patch.object(isolation.sibling_snapshot, "snapshot", side_effect=[(1, 2, {}), OSError()]),
                  patch.object(isolation, "monotonic_ns", side_effect=[5, 20])):
                _, record, _ = measurements.run_job("gzip", job, {}, atomic_stdout=True, siblings=[28])
            self.assertEqual(record, dict(wall_ns=15, sibling_counters=None))

    @unittest.skipUnless(shutil.which("gzip"), "requires GNU gzip")
    def test_strict_runner_saves_dirty_raw_samples_without_printing_a_comparison(self):
        self.check_diagnostic({(0, "qq"): (6, 0)})
        self.check_diagnostic({})

    def check_diagnostic(self, activity):
        donor = recorded(operation="compress", schema=2, arms=NATIVE_AND_FLATE2)
        attach(donor, activity)
        donor["summary"] = None
        donor["schema"] = isolation.REPORT_SCHEMA
        topology = donor["host"][isolation.TOPOLOGY]
        samples = {key: donor[key] for key in ("warmup", "rounds")}
        reasons = ["Missing isolated VmHWM for qq"]
        if activity:
            reasons.append("sibling CPU counter checks")
        if isolation.REPORT_SCHEMA >= 3:
            record_current_inputs(donor)
            if activity:
                samples["rounds"][-1][-1]["ru_inblock"] = 8
                reasons.append("8 input blocks")

        def build(compiler, binary, child_env):
            binary.write_bytes(b"mock candidate")
            return dict(compiler_sha256=run.digest(compiler), receipt=dict(artifact_sha256=run.digest(binary)))

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            scratch, report = root / "scratch", root / "result.json"
            scratch.mkdir()
            args = ["run.py", "--require-isolation", "--comparison", "--qq-bin", sys.executable,
                    "--zlib-ng-native-bin", sys.executable, "--flate2-rust-bin", __file__, "--json", str(report)]
            with (patch.object(sys, "argv", args), patch.object(isolation, "affinity", return_value=[12]),
                  patch.object(isolation, "read_topology", return_value=(topology, [28])),
                  patch.object(run.tempfile, "mkdtemp", return_value=str(scratch)),
                  patch.object(run, "build_qq", side_effect=build),
                  patch.object(run, "capture_runtime", return_value={}),
                  patch.object(run, "make_corpus", side_effect=lambda path, *_: path.write_bytes(b"plain")),
                  patch.object(run, "compare", return_value=samples) as compare,
                  patch.object(run, "summary_rows") as summary_rows, redirect_stdout(StringIO()) as output,
                  redirect_stderr(StringIO()) as errors):
                self.assertEqual(run.main(), 1)
            self.assertEqual(compare.call_args.kwargs["siblings"], [28])
            summary_rows.assert_not_called()
            self.assertNotIn("median ", output.getvalue())
            with self.assertRaises(ValueError) as failure:
                replay(donor, require_isolation=True)
            message = str(failure.exception)
            for reason in reasons:
                self.assertIn(reason, message)
            self.assertIn(message, errors.getvalue())
            diagnostic = replay(donor)
            self.assertIsNone(diagnostic["summary"])
            self.assertEqual(diagnostic["diagnostic"], message)
            self.assertIn(f"artifacts={scratch}", errors.getvalue())
            saved = json.loads(report.read_bytes())
            self.assertIsNone(saved["summary"])
            self.assertEqual(saved["warmup"], samples["warmup"])
            self.assertEqual(saved["rounds"], samples["rounds"])
            self.assertEqual(saved[isolation.VERDICT], donor[isolation.VERDICT])


if __name__ == "__main__":
    unittest.main()
