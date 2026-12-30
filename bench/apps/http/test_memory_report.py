"""Check paired RSS readings in HTTP report summaries."""
import unittest

from load import PERCENTILES, RSS
from report import summarize


class MemorySummaryTest(unittest.TestCase):
    def test_identical_rss_distributions_can_have_different_pairwise_checks(self):
        manifest = {"arms": {"qq": {"binary_sha256": "pinned"}}}
        cfg = dict(workers=[1], connections=[64, 512], rounds=4)
        common = dict.fromkeys(("requests", "span_s", "max_dial_ms", "first_wave_ms", "after_first_wave",
                               "avg_inflight", "startup_fraction"), 1)
        common["latency_us"] = dict.fromkeys(PERCENTILES, 1)
        rows = []
        peaks = [(1536, 1536), (3072, 3072), (None, 2048), (None, None)]
        for connections, final in ((64, (1024, 2048, None, 1024)), (512, (2048, 1024, None, 1024))):
            for round_number, ((vmhwm, wait4), end) in enumerate(zip(peaks, final, strict=True)):
                rows.append(dict(common, id=[round_number, connections, 1, "qq"],
                                 vmhwm_kib=vmhwm, peak_kib=wait4, end_kib=end))
        aligned, crossed = summarize(manifest, cfg, rows)
        for field in RSS:
            self.assertEqual(aligned[field], crossed[field])
        for lower, group in enumerate((aligned, crossed)):
            self.assertEqual(group["rss_checks"], {
                "vmhwm_kib": {"missing": 2, "below_final_rss": lower},
                "peak_kib": {"missing": 1, "below_final_rss": lower},
                "end_kib": {"missing": 1},
            })


if __name__ == "__main__":
    unittest.main()
