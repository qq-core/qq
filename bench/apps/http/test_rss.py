"""Check the saved observations used to report sampled server memory."""

import gzip
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from check import bodies, totals, workload
from load import HEADER
from rss import SAMPLER_SOURCE, summarize, summarize_trace
import rss_report
import run


class RSSObservationTest(unittest.TestCase):
    def test_report_uses_the_transient_value_and_actual_sampling_interval(self):
        data = dict(batch_start_ns=20, batch_end_ns=75,
                    points=[[10, 15, 1024], [33, 36, 4096], [80, 88, 2048]])
        self.assertEqual(summarize_trace(data), dict(samples=3, batch_samples=1, sampled_max_kib=4096,
                                                   max_interval_ns=47, max_read_ns=8))

    def test_observations_must_bracket_the_batch_and_be_ordered_and_positive(self):
        valid = [[10, 15, 1024], [33, 36, 4096], [80, 88, 2048]]
        for points, error in ((valid[:1], "missing"), (valid[:2], "bracket"),
                              ([[10, 21, 1024], *valid[1:]], "bracket"),
                              ([valid[0], [14, 35, 4096], valid[2]], "order or value"),
                              ([valid[0], [33, 36, 0], valid[2]], "order or value"),
                              ([valid[0], [33, 36, True], valid[2]], "invalid RSS observation")):
            with self.subTest(points=points), self.assertRaisesRegex(ValueError, error):
                summarize_trace(dict(batch_start_ns=20, batch_end_ns=75, points=points))

    def test_edge_reads_without_a_complete_in_batch_read_fail(self):
        edges = [[10, 15, 1024], [80, 88, 2048]]
        for points in (edges, [edges[0], [18, 25, 1024], [72, 77, 2048], edges[-1]]):
            with self.subTest(points=points), self.assertRaisesRegex(ValueError, "completed during the batch"):
                summarize_trace(dict(batch_start_ns=20, batch_end_ns=75, points=points))


class RSSReplayTest(unittest.TestCase):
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
            csv.append(f"{i / 1000:.3f},0,{dial},0.0002,0.0003,{size},200")
            count += size
        self.csv = ("\n".join(csv) + "\n").encode()
        raw = gzip.compress(self.csv, mtime=0)
        self.rows, summaries = [], {}
        for i, (r, _, _, name) in enumerate(run.schedule(names, [64], [1], 1)):
            offset = i * 14_000_000_000
            points = [[1, 2, 1024], [5_000_003, 5_000_100, 4096], [13_000_000_000, 13_000_000_022, 2048]]
            trace = dict(batch_start_ns=offset + 100, batch_end_ns=offset + 13_000_000_000,
                         points=[[lo + offset, hi + offset, size] for lo, hi, size in points])
            summary = summarize_trace(trace)
            summaries[name] = [summary]
            self.rows.append(dict(index=i, round=r, program=name, hits=[self.cfg["requests"]], requests=12_000,
                                  response_bytes=count, raw_sha256=sha256(raw).hexdigest(), vmhwm_kib=1234,
                                  peak_kib=1230, end_kib=1200, **trace, **summary))
            run.raw_file(self.out, i).write_bytes(raw)
        self.summary = summarize(self.cfg, summaries)
        run.save(self.out / "rss-summary.json", self.summary)
        self.write_log(self.rows)
        self.verify = self.enterContext(patch.object(run, "verify"))

    def write_log(self, rows):
        (self.out / "rss-observations.ndjson").write_text("".join(json.dumps(row) + "\n" for row in rows))

    def test_replay_checks_the_saved_round_and_recalculates_results(self):
        self.assertEqual(rss_report.replay(self.build, self.out), self.summary)
        self.verify.assert_called_once_with(self.build, run.read(self.build / "build.json"))
        shortened = dict(self.rows[0], batch_end_ns=5_000_000_000,
                         points=[[1, 2, 1024], [1_000, 1_100, 4096], [5_000_000_000, 5_000_000_022, 2048]])
        shortened.update(summarize_trace(shortened))
        overlap = dict(self.rows[0], index=1, program=self.rows[1]["program"])
        for rows, message in ((self.rows[:1], "incomplete RSS observation log"),
                              ([self.rows[0], overlap], "RSS jobs overlap"),
                              (self.rows[::-1], "RSS observation sequence changed"),
                              ([shortened, self.rows[1]], "RSS batch is shorter"),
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

    def test_replay_requires_the_recorded_sampler_source(self):
        source = self.out / SAMPLER_SOURCE
        archived = self.root / "archived-sampler.py"
        source.rename(archived)
        with self.assertRaisesRegex(ValueError, "sampler source does not match"):
            rss_report.replay(self.build, self.out)
        self.assertEqual(rss_report.replay(self.build, self.out, sampler=archived), self.summary)
        source.write_bytes(b"wrong sampler\n")
        with self.assertRaisesRegex(ValueError, "sampler source does not match"):
            rss_report.replay(self.build, self.out)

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
