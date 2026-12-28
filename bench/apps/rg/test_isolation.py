"""Replay the sibling limits from the raw search timing records."""
import unittest
from unittest.mock import patch

import isolation

HOST = dict(cpus=[12, 13], siblings=["12,28", "13,29"], clock_ticks=100)
NS = 1_000_000_000


def sample(name, *, position=None, cpu=28, busy=0, runtime=0):
    if position is None:
        position = int(name == "rg")
    offset = 2 * NS * position
    points = [offset + t for t in (100, 110, 120, 120 + NS, 130 + NS, 140 + NS)]
    busy0, runtime0 = 10 + position * 100, 100 + position * NS
    counters = {str(i): [busy0, runtime0, busy0 + (busy if i == cpu else 0),
                         runtime0 + (runtime if i == cpu else 0)] for i in (28, 29)}
    return dict(name=name, ns=NS, sibling_counters=dict(window_ns=points, counters=counters))


def measured_round(index, *, qq=None, rg=None):
    return dict(index=index, samples=[
        sample("qq", position=2 * index, **(qq or {})), sample("rg", position=2 * index + 1, **(rg or {})),
    ])


class IsolationTest(unittest.TestCase):
    def test_same_core_threads_cannot_qualify_as_two_cores(self):
        rows = [dict(index=0, samples=[dict(name="qq", ns=NS), dict(name="rg", ns=NS)])]
        shared = dict(HOST, cpus=[12, 28], siblings=["12,28", "12,28"])
        self.assertEqual(isolation.assess(rows, shared)["status"], "diagnostic")
        repeated = dict(HOST, siblings=["12,12", "13"])
        self.assertEqual(isolation.assess(rows, repeated)["status"], "diagnostic")
        self.assertEqual(isolation.siblings(dict(HOST, siblings=["12,27-28", "13,29"])), [27, 28, 29])
        self.assertEqual(isolation.assess(rows, dict(HOST, siblings=["12", "13"]))["status"], "qualified")

    def test_cpu_list_obeys_the_receipt_budget_and_launcher_id_range(self):
        self.assertEqual(isolation.cpu_group("12,27-29", 4), {12, 27, 28, 29})
        self.assertEqual(isolation.cpu_group(str(isolation.MAX_CPU_ID), 1), {isolation.MAX_CPU_ID})
        for listed, budget in (("12,27-29", 3), ("12,12-13", 4), ("13-12", 4), ("12,", 4),
                               ("١٢", 1), (str(isolation.MAX_CPU_ID + 1), 1), ("00000000012", 1)):
            with self.subTest(listed=listed, budget=budget):
                self.assertIsNone(isolation.cpu_group(listed, budget))
        with patch.object(isolation, "MAX_TOPOLOGY_CPUS", 3):
            self.assertEqual(isolation.siblings(dict(HOST, siblings=["12,28", "13"])), [28])
            self.assertIsNone(isolation.siblings(HOST))
        self.assertIsNone(isolation.siblings([HOST]))

    def test_launcher_counters_match_the_unsigned_64_bit_receipt_fields(self):
        limit = isolation.MAX_COUNTER
        prefix = [b"0 1 2 3 4 5"]
        evidence = isolation.decode(prefix + [f"28 0 0 {limit} {limit}".encode()], [28])
        self.assertEqual(isolation.deltas(evidence, [28], 1), {28: (limit, limit)})
        with self.assertRaisesRegex(ValueError, "Invalid sibling counter values"):
            isolation.decode(prefix + [f"28 0 0 {limit} {limit + 1}".encode()], [28])
        with self.assertRaisesRegex(ValueError, "Invalid sibling counters for CPU 28"):
            isolation.deltas(dict(evidence, counters={"28": [0, 0, limit + 1, limit]}), [28], 1)

    def test_clock_rate_cannot_dilute_busy_ticks(self):
        rows = [dict(index=0, samples=[sample("qq", busy=6), sample("rg")])]
        expected = [dict(round=1, program="qq", cpus=[28])]
        self.assertEqual(isolation.assess(rows, HOST)["samples_over_limit"], expected)
        for ticks in (None, 0, -1, True, 100.0, 101, 1000, 1 << 63, isolation.MAX_COUNTER):
            with self.subTest(ticks=ticks):
                host = dict(HOST, clock_ticks=ticks)
                self.assertIsNone(isolation.siblings(host))
                self.assertEqual(isolation.assess(rows, host)["status"], "diagnostic")
                with self.assertRaisesRegex(ValueError, "Unexpected Linux clock tick rate"):
                    isolation.over_limit({28: (6, 0)}, NS, ticks, isolation.SAMPLE_PERCENT)

    def test_qualification_cannot_dilute_one_programs_contention(self):
        at_limit = [measured_round(i, qq=dict(busy=1, runtime=10_000_000)) for i in range(2)]
        self.assertEqual(isolation.assess(at_limit, HOST)["status"], "qualified")
        for used in (dict(busy=2), dict(runtime=20_000_000)):
            with self.subTest(used=used):
                rows = [measured_round(i, qq=used) for i in range(2)]
                verdict = isolation.assess(rows, HOST)
                self.assertEqual(verdict["status"], "diagnostic")
                self.assertEqual(verdict["samples_over_limit"], [])
                self.assertEqual(verdict["programs_over_limit"], {"qq": [28]})

    def test_short_spikes_fail_even_when_totals_pass(self):
        rows = [measured_round(i) for i in range(7)]
        rows[-1] = measured_round(6, rg=dict(cpu=29, busy=5, runtime=50_000_000))
        self.assertEqual(isolation.assess(rows, HOST)["status"], "qualified")
        for used in (dict(busy=6), dict(runtime=50_000_001)):
            with self.subTest(used=used):
                rows[-1] = measured_round(6, rg=dict(cpu=29, **used))
                verdict = isolation.assess(rows, HOST)
                self.assertEqual(verdict["samples_over_limit"], [dict(round=7, program="rg", cpus=[29])])
                self.assertEqual(verdict["programs_over_limit"], {})
        rows[-1]["samples"][-1]["sibling_counters"] = None
        verdict = isolation.assess(rows, HOST)
        self.assertEqual(verdict["status"], "diagnostic")
        self.assertEqual(verdict["unavailable_samples"], [dict(round=7, program="rg")])

    def test_invalid_saved_counters_cannot_be_qualified(self):
        def assess(evidence):
            used = dict(sample("qq"), sibling_counters=evidence)
            return isolation.assess([dict(index=0, samples=[used])], HOST)

        good = sample("qq")["sibling_counters"]
        with self.assertRaisesRegex(ValueError, "do not bracket"):
            assess(dict(good, window_ns=[100, 110, 109, 109 + NS, 130 + NS, 140 + NS]))
        with self.assertRaisesRegex(ValueError, "do not bracket"):
            assess(dict(good, window_ns=[100, 110, 120, 121 + NS, 130 + NS, 140 + NS]))
        with self.assertRaisesRegex(ValueError, "Wrong sibling CPUs"):
            assess(dict(good, counters={"28": [10, 100, 10, 100], "31": [10, 100, 10, 100]}))
        with self.assertRaisesRegex(ValueError, "decreased for CPU 29"):
            assess(dict(good, counters={"28": [10, 100, 10, 100], "29": [10, 100, 9, 100]}))
        with self.assertRaisesRegex(ValueError, "overlap between samples"):
            isolation.assess([dict(index=0, samples=[sample("qq"), dict(sample("rg"), sibling_counters=good)])], HOST)

    def test_saved_counter_windows_cannot_restart_between_rounds(self):
        first, second = measured_round(0), measured_round(1)
        current = second["samples"][0]["sibling_counters"]
        good_points = current["window_ns"]
        current["window_ns"] = first["samples"][1]["sibling_counters"]["window_ns"]
        with self.assertRaisesRegex(ValueError, "overlap between samples"):
            isolation.assess([first, second], HOST)
        current["window_ns"] = good_points

        first_end = first["samples"][1]["sibling_counters"]["counters"]["29"][2:]
        current["counters"]["29"] = first_end * 2
        self.assertEqual(isolation.assess([first, second], HOST)["status"], "qualified")
        for counter in (0, 1):
            with self.subTest(counter=counter):
                reset = first_end.copy()
                reset[counter] -= 1
                current["counters"]["29"] = reset * 2
                with self.assertRaisesRegex(ValueError, "decreased between samples on CPU 29"):
                    isolation.assess([first, second], HOST)

        # A missing observation cannot discard the most recent observed values.
        second["samples"][0]["sibling_counters"] = None
        later = second["samples"][1]["sibling_counters"]
        later["counters"]["29"] = [first_end[0], first_end[1] - 1] * 2
        with self.assertRaisesRegex(ValueError, "decreased between samples on CPU 29"):
            isolation.assess([first, second], HOST)


if __name__ == "__main__":
    unittest.main()
