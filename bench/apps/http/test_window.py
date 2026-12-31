"""Protect fixed-window cohort selection and replay against partial results."""

from decimal import Decimal
import gzip
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from audit_spread import replay_csv
from check import ReplySizes, bodies, response_sizes, totals, workload
from load import HEADER, RSS, WINDOW_CLIENT, metrics
from report import summarize
from apps.http import run
from apps.http.run import inputs, raw_file, read_settings, verify_rows

ROWS = [("0", "0.01", "0.04"), ("0.001", "0.01", "0.05"), ("0.09", "0", "0.01"),
        ("0.10", "0", "0.02"), ("0.22", "0", "0.03"), ("0.24", "0", "0.04"),
        ("0.25", "0", "0.02"), ("0.28", "0", "0.01"), ("0.29", "0", "0.02"),
        ("0.30", "0", "0.02"), ("0.31", "0", "0.02")]


def csv(rows, task=None):
    def size(rank):
        if task is None:
            return 1
        account, region, step = task
        return len(totals(account, region, 23 + rank * step, 89 + rank * step))

    records = [f"{t},0,{dial},{dial},{duration},{size(i)},200".encode("ascii")
               for i, (t, dial, duration) in enumerate(rows, 1)]
    return b"\n".join([HEADER, *records]) + b"\n"


def batch(rows=ROWS, window=None):
    return metrics(csv(rows), 2, len(rows), ReplySizes(len(rows), 1, 1), window_ms=window)


def tail_rows():
    short = [(Decimal(100_000 + 3 * i) / 1_000_000, 0, "0.000001") for i in range(9_989)]
    long = [(Decimal(140 + i) / 1000, 0, "0.001") for i in range(10)]
    return [*ROWS[:2], *short, *long, ("0.1595", 0, "0.0015"),
            ("0.17", 0, "0.001"), ("0.18", 0, "0.001"), ("0.19", 0, "0.001")]


class EstablishedWindowTest(unittest.TestCase):
    def test_boundary_counts_use_starts_and_replies_independently(self):
        normal = batch()
        self.assertNotIn("established_window", normal)
        with_window = batch(list(reversed(ROWS)), window=[100, 250])["established_window"]
        self.assertEqual(with_window, dict(starts=3, completions=2, rps=2 / 0.15, p999_us=None))

    def test_startup_and_drain_touching_a_boundary_are_rejected(self):
        starts_at_connecting_reply = [("0", "0.01", "0.10"), *ROWS[1:]]
        with self.assertRaisesRegex(ValueError, "connecting reply"):
            batch(starts_at_connecting_reply, [100, 250])
        with self.assertRaisesRegex(ValueError, "overlap drain"):
            batch(ROWS, [100, 310])
        reply_during_drain = [*ROWS[:5], ("0.24", "0", "0.07"), *ROWS[6:9], ROWS[-1], ROWS[-1]]
        with self.assertRaisesRegex(ValueError, "overlap drain"):
            batch(reply_during_drain, [100, 250])

    def test_connecting_reply_on_a_rounded_nanosecond_boundary(self):
        # The first reply takes exactly 1,750 ms on the pinned client's clock.
        rows = [("1.1404204199999999", "0.001", "0.60957958"), ("1.10", "0.001", "0.01"),
                ("1.76", "0", "0.01"), ("1.79", "0", "0.01"), ("1.81", "0", "0.01"),
                ("1.82", "0", "0.01"), ("1.83", "0", "0.01")]
        with self.assertRaisesRegex(ValueError, "connecting reply"):
            batch(rows, [1750, 1800])

    def test_p999_retains_a_reply_after_the_window(self):
        rows = tail_rows()
        self.assertEqual(batch(rows, [100, 160])["established_window"],
                         dict(starts=10_000, completions=9_999, rps=166_650.0, p999_us=1000.0))
        with self.assertRaisesRegex(ValueError, "oha CSV"):
            metrics(csv(rows[:-1]), 2, len(rows), ReplySizes(len(rows), 1, 1), window_ms=[100, 160])

    def test_independent_replay_qualifies_and_verifies_the_window(self):
        rows = tail_rows()
        tasks = workload("hot", 0)
        n = len(rows)
        expected = response_sizes(tasks, [n], n)
        raw = csv(rows, tasks[0])
        limits = [100, 160]
        sample = metrics(raw, 2, n, expected, window_ms=limits)
        compressed = gzip.compress(raw, mtime=0)
        sample.update(hits=[n], raw_sha256=sha256(compressed).hexdigest())
        fixed = sample["established_window"]
        self.assertEqual(fixed["p999_us"], 1000.0)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "raw.csv.gz"
            path.write_bytes(compressed)
            replay_csv(path, sample, tasks, window_ms=limits)
            for bound, error in (([True, 160], "bounds"), ([10, 160], "connecting reply"),
                                 ([100, 190], "overlap drain")):
                with self.subTest(bound=bound), self.assertRaisesRegex(ValueError, error):
                    replay_csv(path, sample, tasks, window_ms=bound)
            with self.assertRaisesRegex(ValueError, "window setting"):
                replay_csv(path, sample, tasks)
            replay_csv(path, {k: v for k, v in sample.items() if k != "established_window"}, tasks)
            for key, changed in (("starts", fixed["starts"] - 1), ("completions", fixed["completions"] + 1),
                                 ("p999_us", 999.0), ("rps", fixed["rps"] + 1)):
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, "established window"):
                    replay_csv(path, dict(sample, established_window=dict(fixed, **{key: changed})), tasks,
                               window_ms=limits)
            missing = {k: v for k, v in sample.items() if k != "established_window"}
            with self.assertRaisesRegex(ValueError, "window setting"):
                replay_csv(path, missing, tasks, window_ms=limits)

    def test_prepared_window_is_validated_and_recomputed(self):
        tasks = workload("hot", 0)
        contents = bodies(tasks, "hot")
        digest = sha256(contents).hexdigest()
        # Use a valid supported grid with 64 dial-backed replies before the test window.
        rows = [("0", "0.001", "0.01")] * 64 + ROWS[2:] + [("0.35", 0, "0.02")] * 64
        count = len(rows)
        expected = response_sizes(tasks, [count], count)
        raw = csv(rows, tasks[0])
        compressed = gzip.compress(raw, mtime=0)
        binary = "a" * 64
        job = (0, 64, 1, "qq")
        manifest = dict(arms={"qq": dict(binary_sha256=binary)})
        cfg = dict(profile="hot", inputs=[digest], rounds=1, requests=count, connections=[64], workers=[1],
                   smoke=True, hardware=dict(server_cpus=[0], load_cpus=[1], siblings=["0", "1"]),
                   window_ms=[100, 250], oha={"version": WINDOW_CLIENT})
        sample = metrics(raw, 64, count, expected, window_ms=cfg["window_ms"])
        sample.update(id=list(job), hits=[count], raw_sha256=sha256(compressed).hexdigest(),
                      binary_sha256=binary, input_sha256=digest, started="2026-12-27T00:00:00+00:00",
                      server_cpus=[0], load_cpus=[1], **dict.fromkeys(RSS))
        with TemporaryDirectory() as tmp:
            out = Path(tmp)
            settings = out / "settings.json"
            settings.write_text(json.dumps(cfg))
            self.assertEqual(read_settings(out), cfg)
            for bad, message in ((dict(cfg, window_ms=[True, 250]), "bounds"),
                                 (dict(cfg, oha={"version": "another client"}), "unverified")):
                settings.write_text(json.dumps(bad))
                with self.assertRaisesRegex(ValueError, message):
                    read_settings(out)
            inputs(out, 0).write_bytes(contents)
            raw_file(out, 0).write_bytes(compressed)
            log = out / "samples.ndjson"
            log.write_text(json.dumps(sample) + "\n")
            self.assertEqual(verify_rows(out, cfg, manifest, [job], full=True), [sample])
            with patch.object(gzip, "decompress", wraps=gzip.decompress) as unpack:
                replay, = verify_rows(out, cfg, manifest, [job], full=True, after_first_replies=True)
                unpack.assert_called_once_with(compressed)
            self.assertEqual(replay, dict(sample, p999_requests=1, p999_with_setup=0, p999_after_first_replies_us=None))
            raw_file(out, 0).write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "raw CSV changed"):
                verify_rows(out, cfg, manifest, [job], full=True, after_first_replies=True)
            raw_file(out, 0).write_bytes(compressed)
            forgotten = {key: value for key, value in cfg.items() if key != "window_ms"}
            with self.assertRaisesRegex(ValueError, "window setting changed"):
                verify_rows(out, forgotten, manifest, [job], full=True)
            window = sample["established_window"]
            starts = window["starts"]
            for change, message in ((dict(id=[False, *job[1:]]), "sequence"),
                                    (dict(load_cpus=[True]), "CPU sets"),
                                    (dict(requests=float(count)), "requests"),
                                    (dict(established_window=dict(window, starts=float(starts))), "established_window"),
                                    (dict(established_window=dict(window, starts=starts + 1)), "established_window")):
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, message):
                    log.write_text(json.dumps(dict(sample, **change)) + "\n")
                    verify_rows(out, cfg, manifest, [job], full=True)

    def test_failed_window_is_preserved_and_cannot_be_retried(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)
            build, out, pause = p / "build", p / "out", p / "pause"
            build.mkdir()
            manifest = dict(arms={"qq": {"binary_sha256": "a" * 64}}, launcher_sha256="b" * 64)
            (build / "build.json").write_text(json.dumps(manifest))
            active = out / "window-active.json"
            hardware = dict(server_cpus=[0], load_cpus=[1], siblings=["0", "1"])
            argv = ["run.py", str(build), str(out), "--server-cpus", "0", "--load-cpus", "1",
                    "--connections", "64", "--smoke", "--pause-file", str(pause)]

            def rejected(*args, **kwargs):
                self.assertTrue(active.exists())
                self.assertEqual(kwargs, {"window_ms": [100, 250]})
                args[-1].write_bytes(b"preserved CSV")
                raise ValueError("measurement window could overlap drain")

            tool = {"version": WINDOW_CLIENT, "sha256": "c" * 64}
            with (patch.dict(run.os.environ, {"QQ_BIN": ""}), patch.object(run, "verify"),
                  patch.object(run, "hardware", return_value=hardware), patch.object(run, "tool", return_value=tool),
                  patch.object(run, "capture_runtime", return_value={}), patch.object(run, "check_batch_runtime"),
                  patch.object(run, "validate", return_value="a" * 64),
                  patch.object(run, "sample", side_effect=rejected) as sample):
                pause.touch()
                with patch.object(sys, "argv", argv + ["--window-ms", "100", "250"]):
                    with self.assertRaises(SystemExit) as stopped:
                        run.main()
                self.assertEqual(stopped.exception.code, 75)
                self.assertFalse(active.exists())
                pause.unlink()
                with patch.object(sys, "argv", argv + ["--resume"]):
                    with self.assertRaisesRegex(ValueError, "overlap drain"):
                        run.main()
                    self.assertEqual(json.loads(active.read_bytes())["id"], [0, 64, 1, "qq"])
                    self.assertEqual(raw_file(out, 0).with_suffix(".pending").read_bytes(), b"preserved CSV")
                    self.assertEqual((out / "samples.ndjson").read_bytes(), b"")
                    with self.assertRaisesRegex(ValueError, "interrupted measurement window"):
                        run.main()
                    sample.assert_called_once()

    def test_summary_omits_tail_when_a_batch_has_too_few_starts(self):
        row = dict(batch(window=[100, 250]), id=[0, 2, 1, "qq"], **dict.fromkeys(RSS))
        qualified = dict(row["established_window"], starts=10_000, p999_us=21.0)
        pair = [row, dict(row, id=[1, 2, 1, "qq"], established_window=qualified)]
        manifest = dict(arms={"qq": dict(binary_sha256="a" * 64)})
        cfg = dict(workers=[1], connections=[2], rounds=2, window_ms=[100, 250])
        window = next(summarize(manifest, cfg, pair))["established_window"]
        self.assertEqual(window["rps"]["n"], 2)
        self.assertEqual(window["p999_batches"], 1)
        self.assertEqual(window["p999_us"], {"n": 0})
        pair[0] = dict(row, established_window=qualified)
        window = next(summarize(manifest, cfg, pair))["established_window"]
        self.assertEqual(window["p999_us"]["median"], 21.0)


if __name__ == "__main__":
    unittest.main()
