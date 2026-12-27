"""Check latency replay across the last first-reply boundary."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from load import HEADER, metrics
from report import MIN_AFTER_FIRST_REPLIES, add_after_first_replies, p999_after_first_replies


def batch(remaining):
    rows = [HEADER.decode("ascii")]

    def row(start, connect, duration):
        rows.append(f"{start},0,{connect},{duration},{duration},1,200")

    row(0, 0.125, 0.25)
    row(0.125, 0.125, 3.875)
    for i in range(12):
        row(0.25 + i * 0.25, 0, 0.25)
    row(3.5, 0, 0.75)
    # A request starting exactly at the last first reply is one of the ten longest remaining requests.
    for i in range(remaining):
        duration = 0.25 if i == 0 else 0.125 if i >= remaining - 9 else 0.03125
        row(4 + i * 0.25, 0, duration)
    return "\n".join(rows).encode("ascii"), 2, len(rows) - 1, len(rows) - 1


class FirstRepliesTest(unittest.TestCase):
    def test_replay_pairs_each_start_with_its_duration(self):
        data = batch(MIN_AFTER_FIRST_REPLIES)
        old = metrics(*data)
        self.assertEqual(old["after_first_wave"], MIN_AFTER_FIRST_REPLIES)
        self.assertEqual(old["latency_us"]["p99.9"], 250_000)
        self.assertEqual(p999_after_first_replies(data[0], old["after_first_wave"]), 125_000)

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


if __name__ == "__main__":
    unittest.main()
