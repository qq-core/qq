"""Check latency replay and memory reporting."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from load import HEADER, metrics
from report import MIN_AFTER_FIRST_REPLIES, add_after_first_replies, markdown, p999_after_first_replies


def batch(remaining):
    rows = [HEADER.decode("ascii")]

    def row(start, connect, duration):
        rows.append(f"{start},0,{connect},{duration},{duration},1,200")

    row(0, 0.125, 0.25)
    row(0.125, 0.125, 3.875)
    for i in range(12):
        row(0.25 + i * 0.25, 0, 0.25)
    row(3.5, 0, 0.75)
    # The start at the cutoff and the penultimate start both contribute to the upper tail.
    # The penultimate reply finishes after the final request starts.
    for i in range(remaining):
        duration = 0.125 if i < 10 else 0.75 if i == remaining - 2 else 0.03125
        row(4 + i * 0.25, 0, duration)
    return "\n".join(rows).encode("ascii"), 2, len(rows) - 1, len(rows) - 1


class FirstRepliesTest(unittest.TestCase):
    def test_replay_keeps_cutoff_start_and_drain_completions(self):
        count = MIN_AFTER_FIRST_REPLIES + 3
        data = batch(count)
        sample = metrics(*data)
        self.assertEqual(sample["after_first_wave"], count)
        self.assertEqual(sample["latency_us"]["p99.9"], 250_000)
        self.assertEqual(p999_after_first_replies(data[0], count), 125_000)

    def test_too_few_requests_for_tail_percentile(self):
        data = batch(MIN_AFTER_FIRST_REPLIES - 1)
        self.assertIsNone(p999_after_first_replies(data[0], metrics(*data)["after_first_wave"]))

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
