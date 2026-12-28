"""Check the saved observations used to report sampled server memory."""

import unittest

from rss import summarize_trace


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


if __name__ == "__main__":
    unittest.main()
