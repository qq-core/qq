"""Check that the client CPU observation stays separate from the server and CSV metrics."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

import load
from report import summarize


class ClientUsageTest(unittest.TestCase):
    def test_client_usage_is_the_delta_for_one_child(self):
        events = []

        def usage(scope):
            self.assertEqual(scope, load.resource.RUSAGE_CHILDREN)
            events.append("usage")
            elapsed = 0 if len(events) == 1 else 1
            return SimpleNamespace(ru_utime=33 + elapsed * .35, ru_stime=5 + elapsed * .15)

        def wall():
            events.append("clock")
            return 12_000_000_000 + (len(events) == 4) * 500_000_000

        def execute(cmd, timeout):
            self.assertEqual((cmd, timeout), (["oha"], 120))
            events.append("run")
            return b"original bytes"

        with (patch.object(load.resource, "getrusage", side_effect=usage),
              patch.object(load.time, "monotonic_ns", side_effect=wall),
              patch.object(load.subprocess, "check_output", side_effect=execute)):
            raw, record = load.run_client(["oha"])
        self.assertEqual(events, ["usage", "clock", "run", "clock", "usage"])
        self.assertEqual(raw, b"original bytes")
        self.assertEqual(record, dict(wall_ns=500_000_000, user_us=350_000, system_us=150_000))

    def test_new_rows_reject_missing_or_impossible_usage_and_report_core_share(self):
        stats = dict(wall_ns=1_000_000_000, user_us=500_000, system_us=250_000)
        row = dict.fromkeys(("rps", *load.RSS, "max_dial_ms", "first_wave_ms", "after_first_wave",
                             "avg_inflight", "startup_fraction"), 1)
        row.update(span_s=.75, id=[0, 64, 1, "qq"], latency_us=dict.fromkeys(load.PERCENTILES, 1),
                   load_cpus=[1, 2], client_usage=stats)
        cfg = dict(workers=[1], connections=[64], rounds=1)
        manifest = {"arms": {"qq": {"binary_sha256": "pinned"}}}
        self.assertNotIn("client_cpu_percent", next(summarize(manifest, cfg, [row])))
        item = next(summarize(manifest, dict(cfg, client_usage=True), [row]))
        self.assertEqual(item["client_cpu_percent"]["median"], 37.5)
        self.assertEqual(item["client_wall_ms"]["median"], 1000)
        for bad in (None, dict(stats, user_us=True), dict(stats, system_us=-1), dict(stats, wall_ns=749_999_999)):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "invalid load client usage"):
                load.verify_client_usage(dict(row, client_usage=bad))
        self.assertEqual(load.verify_client_usage(row), stats)


if __name__ == "__main__":
    unittest.main()
