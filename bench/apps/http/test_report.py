"""Check latency replay and memory reporting."""
import gzip
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from check import ReplySizes
from load import HEADER, RSS, metrics
from report import AFTER_FIRST_REPLIES, MIN_AFTER_FIRST_REPLIES, add_after_first_replies, first_reply_stats
from report import markdown, summarize


def batch(remaining, late=False):
    rows = [HEADER.decode("ascii")]

    def row(start, connect, duration):
        rows.append(f"{start / 32},0,{connect / 32},{duration / 32},{duration / 32},1,200")

    row(0, 0.125, 0.25)
    row(0.125, 0.125, 4 if late else 3.875)
    for i in range(12):
        row(0.25 + i * 0.25, 0, 0.25)
    row(3.5, 0, 0.5 if late else 0.75)
    # The start at the cutoff and the penultimate start both contribute to the upper tail.
    # The penultimate reply finishes after the final request starts.
    for i in range(remaining):
        duration = 0.125 if i < 10 else 0.75 if i == remaining - 2 else 0.03125
        row(4 + i * 0.25, 0, duration)
    count = len(rows) - 1
    return "\n".join(rows).encode("ascii"), 2, count, ReplySizes(count, 1, 1)


def decimal_cutoff_batch(count):
    rows = [HEADER, b"0.1,0,0.01,0.01,0.2,1,200"]
    for i in range(count):
        start = 300_000_000 + 25_000 * i
        duration = "0.00001" if i <= 10 else "0.000001"
        rows.append(f"0.{start:09d},0,0,0,{duration},1,200".encode("ascii"))
    return b"\n".join(rows) + b"\n"


class FirstRepliesTest(unittest.TestCase):
    def test_replay_keeps_cutoff_start_and_drain_completions(self):
        count = MIN_AFTER_FIRST_REPLIES + 3
        data = batch(count)
        sample = metrics(*data)
        self.assertEqual(sample["after_first_wave"], count)
        self.assertEqual(sample["latency_us"]["p99.9"], 7_812.5)
        tail = first_reply_stats(data[0], sample["latency_us"]["p99.9"])
        self.assertEqual(tail[AFTER_FIRST_REPLIES], 3_906.25)
        # Thirteen requests tie at the cutoff, including the first connection.
        self.assertEqual((tail["p999_with_setup"], tail["p999_requests"]), (2, 16))

    def test_late_connection_keeps_both_full_tails_but_withholds_partial_estimate(self):
        manifest = {"arms": {"qq": {"binary_sha256": "pinned"}}}
        cfg = dict(workers=[1], connections=[2], rounds=2)
        rows = []
        for i in range(2):
            data = batch(MIN_AFTER_FIRST_REPLIES, late=i == 1)
            row = metrics(*data)
            row.update(dict.fromkeys(RSS, 1024))
            row.update(first_reply_stats(data[0], row["latency_us"]["p99.9"]))
            rows.append(dict(row, id=[i, 2, 1, "qq"]))
        result, = summarize(manifest, cfg, rows, after_first_replies=True)
        self.assertEqual(result["p99.9"]["n"], 2)
        self.assertEqual((result["p999_with_setup"], result["p999_requests"]), (4, 32))
        self.assertEqual(result["after_first_replies_batches"], 1)
        self.assertEqual(result[AFTER_FIRST_REPLIES], {"n": 0})

    def test_decimal_cutoff_preserves_the_exact_start_and_saved_count(self):
        for count in (9_999, 10_000, 11_000):
            with self.subTest(count=count), TemporaryDirectory() as temp:
                data = decimal_cutoff_batch(count)
                sample = metrics(data, 1, count + 1, ReplySizes(count + 1, 1, 1))
                self.assertEqual(sample["after_first_wave"], count)
                # Adding tail statistics must still leave a saved legacy count untouched.
                sample["after_first_wave"] = count - 1
                out = Path(temp)
                compressed = gzip.compress(data, mtime=0)
                (out / "0000.csv.gz").write_bytes(compressed)
                sample["raw_sha256"] = sha256(compressed).hexdigest()
                add_after_first_replies(out, [sample], None)
                expected = 10.0 if count >= MIN_AFTER_FIRST_REPLIES else None
                self.assertEqual(sample["p999_after_first_replies_us"], expected)
                self.assertEqual(sample["after_first_wave"], count - 1)

    def test_replay_requires_the_original_csv(self):
        with TemporaryDirectory() as temp:
            out = Path(temp)
            (out / "0000.csv.gz").write_bytes(b"later contents")
            row = {"after_first_wave": MIN_AFTER_FIRST_REPLIES, "raw_sha256": "0" * 64}
            with self.assertRaisesRegex(ValueError, "raw CSV changed"):
                add_after_first_replies(out, [row], None)


class MemoryReportTest(unittest.TestCase):
    def test_missing_and_undercounted_peaks_disclaim_peak_ranking(self):
        hardware = dict(server_cpus=[0], load_cpus=[1], siblings=["0", "1"], governors=[None, None],
                        model="Test CPU", kernel="test")
        cfg = dict(hardware=hardware, rounds=1, requests=12_000, smoke=True, profile="hot",
                   oha={"version": "test"}, build="digest")
        arm = dict(label="qq", compile_ms=1, stripped_bytes=1, prod_o200k=1, test_o200k=0,
                   qq_pretty_prod_o200k=1, build=["qq", "build", "--release"], files={}, binary_sha256="0" * 64)
        manifest = dict(arms={"qq": arm}, tools={}, base_commit=None)
        sample = dict(vmhwm_kib=2048, peak_kib=2048, end_kib=2048)
        caveat = "These readings cannot support a peak RSS ranking."
        with self.subTest(case="consistent"):
            self.assertNotIn(caveat, markdown(manifest, cfg, [sample], [], "control", "samples"))
        for field, value in (("vmhwm_kib", 1792), ("peak_kib", 1792), ("vmhwm_kib", None),
                             ("peak_kib", None), ("end_kib", None)):
            with self.subTest(field=field, value=value):
                row = dict(sample, **{field: value})
                self.assertIn(caveat, markdown(manifest, cfg, [row], [], "control", "samples"))


if __name__ == "__main__":
    unittest.main()
