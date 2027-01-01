"""Check the saved observations used to report sampled server memory."""

from argparse import Namespace
from contextlib import nullcontext, redirect_stdout
from functools import partial
import gzip
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch

from check import bodies, response_sizes, totals, workload
from load import HEADER
import load
from rss import SAMPLER_SOURCE, capture, check_observer, observe, summarize, summarize_trace
import rss
import rss_report
from apps.http import run


class RSSObservationTest(unittest.TestCase):
    def test_sampler_rechecks_its_own_mask_after_the_last_read(self):
        trace = {}
        check = partial(check_observer, 3, "1,3", "performance")
        with (patch.object(os, "sched_setaffinity", create=True),
              patch.object(os, "sched_getaffinity", return_value={3}, create=True) as mask,
              patch.object(run, "physical", return_value="1,3"),
              patch.object(run, "governor", return_value="performance"),
              patch("rss.server_proc", return_value=nullcontext(42)),
              patch("rss.read_rss", return_value=[1, 2, 1024]) as read,
              self.assertRaisesRegex(RuntimeError, "could not sample") as failed):
            with observe(123, exe="qq", cpu=3, interval_ms=1000, trace=trace, check=check):
                mask.return_value = {3, 4}
        self.assertIn("observer affinity", str(failed.exception.__cause__))
        self.assertGreaterEqual(read.call_count, 2)
        self.assertNotIn("points", trace)

    def test_vmhwm_uses_only_observed_pairs_and_compares_equal_values_correctly(self):
        rows = [dict(vmhwm_kib=4, end_kib=4, sampled_max_kib=4),
                dict(vmhwm_kib=6, end_kib=None, sampled_max_kib=7),
                dict(vmhwm_kib=None, end_kib=8, sampled_max_kib=9)]
        self.assertEqual(rss.summarize_peak(rows, "vmhwm_kib"),
                         dict(median_kib=5, readings=2, final_comparisons=1, below_final_rss=0, below_sampled_rss=1))

    def summary(self, points):
        ns = 1_000_000
        data = dict(batch_start_ns=20 * ns, batch_end_ns=75 * ns,
                    points=[[lo * ns, hi * ns, size] for lo, hi, size in points])
        return summarize_trace(data, dict(hardware={}, interval_ms=5))

    def test_report_uses_the_transient_value_and_actual_sampling_interval(self):
        # The first wait is exactly 5 ms. The last read follows shutdown without waiting.
        result = self.summary([[10, 15, 1024], [20, 73, 4096], [75, 83, 2048]])
        self.assertEqual(result, dict(samples=3, batch_samples=1, sampled_max_kib=4096,
                                      max_interval_ns=55_000_000, max_read_ns=53_000_000))

    def test_observations_must_bracket_the_batch_and_be_ordered_and_positive(self):
        valid = [[10, 15, 1024], [33, 36, 4096], [80, 88, 2048]]
        for points, error in ((valid[:1], "missing"), (valid[:2], "bracket"),
                              ([[10, 21, 1024], *valid[1:]], "bracket"),
                              ([valid[0], [14, 35, 4096], valid[2]], "order or value"),
                              ([valid[0], [33, 36, 0], valid[2]], "order or value"),
                              ([valid[0], [33, 36, True], valid[2]], "invalid RSS observation")):
            with self.subTest(points=points), self.assertRaisesRegex(ValueError, error):
                self.summary(points)

    def test_edge_reads_without_a_complete_in_batch_read_fail(self):
        edges = [[10, 13, 1024], [80, 88, 2048]]
        for points in (edges, [edges[0], [18, 25, 1024], [72, 77, 2048], edges[-1]]):
            with self.subTest(points=points), self.assertRaisesRegex(ValueError, "completed during the batch"):
                self.summary(points)


class RSSRunTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.build, self.out = (self.root / name for name in ("build", "out"))
        self.build.mkdir()
        self.out.mkdir()
        names = ["qq", "hyper"]
        hashes = dict(qq="1" * 64, hyper="2" * 64, measure="3" * 64, oha="4" * 64)
        manifest = dict(arms={name: dict(binary_sha256=hashes[name]) for name in names},
                        launcher_sha256=hashes["measure"])
        manifest_path = self.build / "build.json"
        manifest_path.write_text(json.dumps(manifest) + "\n")
        tasks = workload("hot", 0)
        workload_bytes = bodies(tasks, "hot")
        run.inputs(self.out, 0).write_bytes(workload_bytes)
        sampler = self.out / SAMPLER_SOURCE
        sampler.write_bytes(b"recorded RSS sampler\n")
        self.cfg = dict(build_sha256=run.digest(manifest_path), programs=names, binary_sha256=hashes,
                        oha=dict(sha256=hashes["oha"]), runtime=dict(libraries={k: [] for k in hashes},
                                                                   settings_sha256="5" * 64),
                        hardware=dict(server_cpus=[1], load_cpus=[2], observer_cpu=3, observer_siblings="1,3",
                                      siblings=["1,3", "2,4"], observer_shares_core=True),
                        connections=64, requests=12_000, rounds=1, smoke=True, load_workers=1, interval_ms=5,
                        sampler_sha256=run.digest(sampler), profile="hot", inputs=[run.digest(run.inputs(self.out, 0))])
        run.save(self.out / "rss-settings.json", self.cfg)
        run.save(self.out / "rss-controls.json", dict.fromkeys(names, "7" * 64))
        account, region, step = tasks[0]
        csv = [HEADER.decode()]
        count = 0
        for i in range(self.cfg["requests"]):
            size = len(totals(account, region, 23 + (i + 1) * step, 89 + (i + 1) * step))
            dial = "0.0001" if i < self.cfg["connections"] else "0"
            csv.append(f"{1 + i / 1000:.3f},0,{dial},0.0002,0.0003,{size},200")
            count += size
        self.csv = ("\n".join(csv) + "\n").encode()
        self.rows, summaries = [], {}
        for i, (r, _, _, name) in enumerate(run.schedule(names, [64], [1], 1)):
            duration = b"0.0003" if i == 0 else b"0.0004"
            raw = gzip.compress(self.csv.replace(b"0.0003", duration), mtime=0)
            offset = i * 14_000_000_000
            points = [[1, 2, 1024], [5_000_003, 5_000_100, 4096], [13_000_000_000, 13_000_000_022, 2048]]
            trace = dict(batch_start_ns=offset + 100, batch_end_ns=offset + 13_000_000_000,
                         points=[[lo + offset, hi + offset, size] for lo, hi, size in points])
            summary = summarize_trace(trace, self.cfg)
            summaries[name] = [summary]
            self.rows.append(dict(index=i, round=r, program=name, hits=[self.cfg["requests"]], requests=12_000,
                                  response_bytes=count, raw_sha256=sha256(raw).hexdigest(), vmhwm_kib=1232,
                                  peak_kib=1228, end_kib=1200, **trace, **summary))
            run.raw_file(self.out, i).write_bytes(raw)
        self.summary = summarize(self.cfg, summaries)
        run.save(self.out / "rss-summary.json", self.summary)
        vmhwm = dict(median_kib=1232, readings=1, final_comparisons=1, below_final_rss=0, below_sampled_rss=1)
        wait4 = dict(vmhwm, median_kib=1228)
        self.expected = dict(self.summary, programs={name: dict(values, vmhwm=vmhwm, wait4=wait4)
                                                     for name, values in self.summary["programs"].items()})
        self.expected["note"] += " This run lacks input digests. Its readings cannot support a peak RSS ranking."
        self.write_log(self.rows)
        self.verify = self.enterContext(patch.object(run, "verify"))

    def write_log(self, rows):
        (self.out / "rss-observations.ndjson").write_text("".join(json.dumps(row) + "\n" for row in rows))

    def mock_capture(self, *, pause_after_first=False):
        pause, out, oha = (self.root / name for name in ("quiet", "capture", "oha"))
        oha.write_bytes(b"load generator")
        args = Namespace(build=self.build, out=out, pause_file=pause, interval_ms=5, server_cpus=[1], load_cpus=[2],
                         observer_cpu=3, load_workers=1, connections=64, oha=str(oha), smoke=True, profile="hot")
        batches = iter(self.rows)

        def finish_batch(*args, observe):
            row = next(batches)
            args[-1].write_bytes(run.raw_file(self.out, row["index"]).read_bytes())
            observe.keywords["trace"].update({key: row[key] for key in ("batch_start_ns", "batch_end_ns", "points")})
            if pause_after_first:
                pause.touch()
            data = gzip.decompress(args[-1].read_bytes())
            expected = response_sizes(workload("hot", 0), row["hits"], row["requests"])
            return dict(row, **load.metrics(data, self.cfg["connections"], row["requests"], expected))

        self.enterContext(patch.object(os, "sched_getaffinity", return_value={1, 2, 3}, create=True))
        self.enterContext(patch.object(run, "hardware", return_value=dict(self.cfg["hardware"])))
        self.enterContext(patch.object(run, "physical", return_value="1,3"))
        self.enterContext(patch.object(run, "capture_runtime", return_value=self.cfg["runtime"]))
        self.enterContext(patch.object(run, "check_batch_runtime"))
        self.enterContext(patch.object(run, "tool", return_value=dict(sha256=run.digest(oha))))
        validate = self.enterContext(patch.object(load, "validate", return_value="7" * 64))
        sample = self.enterContext(patch.object(load, "sample", side_effect=finish_batch))
        return args, validate, sample

    def test_capture_yields_after_recording_the_current_batch(self):
        args, validate, sample = self.mock_capture(pause_after_first=True)
        pause, out = args.pause_file, args.out
        pause.touch()
        with self.assertRaises(SystemExit) as blocked:
            capture(args)
        self.assertEqual(blocked.exception.code, 75)
        self.assertFalse(out.exists())
        validate.assert_not_called()
        sample.assert_not_called()
        pause.unlink()
        with self.assertRaises(SystemExit) as blocked:
            capture(args)
        self.assertEqual(blocked.exception.code, 75)
        self.assertEqual(validate.call_count, 2)
        sample.assert_called_once()
        records = (out / "rss-observations.ndjson").read_text().splitlines()
        self.assertEqual(len(records), 1)
        self.assertEqual(json.loads(records[0])["raw_sha256"], run.digest(run.raw_file(out, 0)))
        self.assertFalse(run.raw_file(out, 1).exists())
        self.assertFalse((out / "rss-summary.json").exists())

    def test_capture_binds_peak_readings_and_run_inputs_even_when_sampled_maxima_match(self):
        args, _, _ = self.mock_capture()
        with redirect_stdout(StringIO()) as output:
            capture(args)
        live = call(self.build, run.read(self.build / "build.json"), live=True)
        self.assertEqual(self.verify.call_args_list, [live, live])
        out = args.out
        replay = rss_report.replay(self.build, out)
        self.assertEqual(replay["programs"], self.expected["programs"])
        self.assertNotIn("lacks input digests", replay["note"])
        self.assertEqual(run.read(out / "rss-summary.json"), replay)
        self.assertIn("median wait4 peak 1228 KiB", output.getvalue())
        self.assertIn("1 of 1 below sampled RSS", output.getvalue())
        self.assertIn("cannot support a peak RSS ranking", output.getvalue())
        for source in ("vmhwm", "wait4"):
            changed = run.read(out / "rss-summary.json")
            changed["programs"]["qq"][source]["below_sampled_rss"] = 0
            run.save(out / "rss-summary.json", changed)
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "RSS run summary changed"):
                rss_report.replay(self.build, out)
            run.save(out / "rss-summary.json", replay)
        log = out / "rss-observations.ndjson"
        rows = [json.loads(line) for line in log.read_bytes().splitlines()]
        rows[0]["vmhwm_kib"] = 8192
        altered = "".join(json.dumps(row) + "\n" for row in rows).encode()
        settings = dict(run.read(out / "rss-settings.json"), interval_ms=6)
        controls = dict.fromkeys(self.cfg["programs"], "8" * 64)
        for path, changed in ((log, altered), (out / "rss-settings.json", json.dumps(settings).encode()),
                              (out / "rss-controls.json", json.dumps(controls).encode())):
            with self.subTest(path=path):
                original = path.read_bytes()
                path.write_bytes(changed)
                with self.assertRaisesRegex(ValueError, "RSS inputs changed"):
                    rss_report.replay(self.build, out)
                path.write_bytes(original)
        run.save(out / "rss-summary.json", self.summary)
        with self.assertRaisesRegex(ValueError, "RSS inputs changed"):
            rss_report.replay(self.build, out)

    def test_capture_checks_the_saved_interval_before_recording_its_digest(self):
        args, validate, _ = self.mock_capture()
        save = run.save

        def change_interval(path, data):
            save(path, dict(data, interval_ms=1) if path.name == "rss-settings.json" else data)

        with patch.object(run, "save", side_effect=change_interval), redirect_stdout(StringIO()):
            with self.assertRaisesRegex(ValueError, "RSS record changed"):
                capture(args)
        validate.assert_not_called()

    def test_capture_rechecks_earlier_batches_before_writing_a_summary(self):
        args, _, sample = self.mock_capture()
        finish = sample.side_effect

        def change_first(*args, **kwargs):
            row = finish(*args, **kwargs)
            if row["index"] == 1:
                run.raw_file(args[-1].parent, 0).write_bytes(b"replaced")
            return row

        sample.side_effect = change_first
        with redirect_stdout(StringIO()) as output, self.assertRaisesRegex(ValueError, "RSS inputs changed"):
            capture(args)
        self.assertEqual(output.getvalue(), "")
        self.assertFalse((args.out / "rss-summary.json").exists())

    def test_replay_rechecks_inputs_after_the_last_csv(self):
        def change_input(*args):
            summary = summarize(*args)
            path.write_bytes(original + b" ")
            return summary

        for path in (self.out / "rss-summary.json", self.build / "build.json", self.out / SAMPLER_SOURCE,
                     run.inputs(self.out, 0), run.raw_file(self.out, 0)):
            with self.subTest(path=path), patch.object(rss_report, "summarize", side_effect=change_input):
                original = path.read_bytes()
                try:
                    with self.assertRaisesRegex(ValueError, "RSS inputs changed"):
                        rss_report.replay(self.build, self.out)
                finally:
                    path.write_bytes(original)
        self.assertEqual(rss_report.replay(self.build, self.out), self.expected)

    def test_older_summaries_are_checked_before_adding_missing_peak_counts(self):
        path = self.out / "rss-summary.json"
        files = ("rss-settings.json", "rss-controls.json", "rss-observations.ndjson")
        for schema in (2, 3):
            run.save(self.out / files[0], dict(self.cfg, rss_schema=schema))
            saved = run.read(path)
            if schema == 3:
                for name, values in saved["programs"].items():
                    values["vmhwm"] = self.expected["programs"][name]["vmhwm"]
            saved["input_sha256"] = {name: run.digest(self.out / name) for name in files}
            run.save(path, saved)
            with self.subTest(schema=schema):
                expected = dict(saved, programs=self.expected["programs"])
                self.assertEqual(rss_report.replay(self.build, self.out), expected)
                self.assertEqual(run.read(path), saved)
                self.write_log([dict(self.rows[0], peak_kib=8192), self.rows[1]])
                with self.assertRaisesRegex(ValueError, "RSS inputs changed"):
                    rss_report.replay(self.build, self.out)
                self.write_log(self.rows)
        changed = run.read(path)
        changed["programs"]["qq"]["vmhwm"]["median_kib"] = 8192
        run.save(path, changed)
        with self.assertRaisesRegex(ValueError, "RSS run summary changed"):
            rss_report.replay(self.build, self.out)

    def test_observer_masks_must_agree_with_every_measured_core(self):
        manifest = run.read(self.build / "build.json")
        hw = self.cfg["hardware"]
        for cpu, mask, shared in ((3, "3,1", True), (5, "5-6", False)):
            saved = dict(hw, observer_cpu=cpu, observer_siblings=mask, observer_shares_core=shared)
            self.assertEqual(rss_report.verify_settings(dict(self.cfg, hardware=saved), manifest), self.cfg["programs"])
        for mask in ("1,3", "3", "3,4", "5"):
            saved = dict(hw, observer_siblings=mask, observer_shares_core=False)
            with self.subTest(mask=mask), self.assertRaisesRegex(ValueError, "RSS observer"):
                rss_report.verify_settings(dict(self.cfg, hardware=saved), manifest)
        args, validate, _ = self.mock_capture()
        with patch.object(run, "physical", return_value="3"), self.assertRaisesRegex(ValueError, "RSS observer"):
            capture(args)
        validate.assert_not_called()

    def test_replay_yields_between_csv_checks_without_changing_the_saved_run(self):
        pause = self.root / "quiet"
        summary = self.out / "rss-summary.json"
        original = summary.read_bytes()
        replay_row = rss_report.replay_row

        def finish_row(*args):
            result = replay_row(*args)
            pause.touch()
            return result

        with patch.object(rss_report, "replay_row", side_effect=finish_row) as check:
            with self.assertRaises(SystemExit) as blocked:
                rss_report.replay(self.build, self.out, pause=pause)
            self.assertEqual(blocked.exception.code, 75)
            check.assert_called_once()
        self.assertEqual(original, summary.read_bytes())
        pause.unlink()
        self.assertEqual(rss_report.replay(self.build, self.out, pause=pause), self.expected)

    def test_replay_distinguishes_counts_from_equal_booleans_and_floats(self):
        stats = self.summary["programs"]["qq"]
        for field, value in (("runs", True), ("median_sampled_max_kib", float(stats["median_sampled_max_kib"]))):
            with self.subTest(field=field), patch.dict(stats, {field: value}):
                run.save(self.out / "rss-summary.json", self.summary)
                with self.assertRaisesRegex(ValueError, "RSS run summary changed"):
                    rss_report.replay(self.build, self.out)

    def test_capture_and_replay_require_a_full_wait_after_the_previous_read(self):
        # Start times are over 5 ms apart but the wait is one nanosecond short.
        self.rows[0]["points"][0][1] = 4
        self.write_log(self.rows)
        with self.assertRaisesRegex(ValueError, "sampling interval"):
            rss_report.replay(self.build, self.out)
        args, _, _ = self.mock_capture()
        with self.assertRaisesRegex(ValueError, "sampling interval"):
            capture(args)
        self.assertFalse((args.out / "rss-summary.json").exists())

    def test_replay_checks_the_saved_round_and_recalculates_results(self):
        self.assertEqual(rss_report.replay(self.build, self.out), self.expected)
        verify = call(self.build, run.read(self.build / "build.json"))
        self.assertEqual(self.verify.call_args_list, [verify, verify])
        shortened = dict(self.rows[0], batch_end_ns=12_500_000_000,
                         points=[[1, 2, 1024], [5_000_003, 5_000_100, 4096], [12_500_000_000, 12_500_000_022, 2048]])
        shortened.update(summarize_trace(shortened, self.cfg))
        overlap = dict(self.rows[0], index=1, program=self.rows[1]["program"], raw_sha256=self.rows[1]["raw_sha256"])
        for rows, message in ((self.rows[:1], "incomplete RSS observation log"),
                              ([self.rows[0], overlap], "RSS jobs overlap"),
                              (self.rows[::-1], "RSS observation sequence changed"),
                              ([shortened, self.rows[1]], "last reply"),
                              ([dict(self.rows[0], sampled_max_kib=4095), self.rows[1]],
                               "RSS observation summary changed")):
            with self.subTest(message=message):
                self.write_log(rows)
                with self.assertRaisesRegex(ValueError, message):
                    rss_report.replay(self.build, self.out)
        self.write_log(self.rows)
        summary = dict(self.summary, note="changed")
        run.save(self.out / "rss-summary.json", summary)
        with self.assertRaisesRegex(ValueError, "RSS run summary changed"):
            rss_report.replay(self.build, self.out)

    def test_replay_checks_every_memory_reading_even_below_the_sampled_maximum(self):
        for key in ("vmhwm_kib", "end_kib", "peak_kib", "points"):
            row = dict(self.rows[0])
            if key == "points":
                row[key] = [[1, 2, 1023], *row[key][1:]]
            else:
                row[key] = 1023
            self.write_log([row, self.rows[1]])
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key if key != "points" else "RSS"):
                rss_report.replay(self.build, self.out)

    def test_replay_requires_the_recorded_sampler_source(self):
        source = self.out / SAMPLER_SOURCE
        archived = self.root / "archived-sampler.py"
        source.rename(archived)
        with self.assertRaisesRegex(ValueError, "sampler source does not match"):
            rss_report.replay(self.build, self.out)
        self.assertEqual(rss_report.replay(self.build, self.out, sampler=archived), self.expected)
        source.write_bytes(b"wrong sampler\n")
        with self.assertRaisesRegex(ValueError, "sampler source does not match"):
            rss_report.replay(self.build, self.out)

    def test_missing_and_low_readings_are_paired_independently_for_each_peak(self):
        self.write_log([dict(self.rows[0], vmhwm_kib=None, peak_kib=1196),
                        dict(self.rows[1], vmhwm_kib=1196, peak_kib=None)])
        programs = rss_report.replay(self.build, self.out)["programs"]
        missing = dict(median_kib=None, readings=0, final_comparisons=0, below_final_rss=0, below_sampled_rss=0)
        low = dict(median_kib=1196, readings=1, final_comparisons=1, below_final_rss=1, below_sampled_rss=1)
        for row, absent, present in zip(self.rows, ("vmhwm", "wait4"), ("wait4", "vmhwm"), strict=True):
            self.assertEqual(programs[row["program"]][absent], missing)
            self.assertEqual(programs[row["program"]][present], low)
        self.assertEqual(run.read(self.out / "rss-summary.json"), self.summary)

    def test_recompressed_http_trace_cannot_stand_in_for_another_rss_batch(self):
        raw = gzip.compress(self.csv.replace(b"0.0003", b"3e-4"), mtime=1)
        self.assertNotEqual(sha256(raw).hexdigest(), self.rows[0]["raw_sha256"])
        run.raw_file(self.out, 1).write_bytes(raw)
        self.rows[1]["raw_sha256"] = sha256(raw).hexdigest()
        self.write_log(self.rows)
        with self.assertRaisesRegex(ValueError, "repeated HTTP CSV"):
            rss_report.replay(self.build, self.out)
        args, _, _ = self.mock_capture()
        with self.assertRaisesRegex(ValueError, "repeated HTTP CSV"):
            capture(args)
        self.assertFalse((args.out / "rss-summary.json").exists())

    def test_replayed_http_counts_are_checked_even_with_an_updated_csv_digest(self):
        raw = gzip.compress(self.csv.replace(b",200\n", b",503\n", 1), mtime=0)
        run.raw_file(self.out, 0).write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "RSS raw CSV changed"):
            rss_report.replay(self.build, self.out)
        changed = dict(self.rows[0], raw_sha256=sha256(raw).hexdigest())
        self.write_log([changed, self.rows[1]])
        with self.assertRaisesRegex(ValueError, "503"):
            rss_report.replay(self.build, self.out)


if __name__ == "__main__":
    unittest.main()
