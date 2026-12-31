"""Check treatment order through the warmup, block and cycle boundaries."""
from collections import Counter
from itertools import pairwise, permutations
import json
import unittest
from unittest.mock import patch

import run
import test_report


class HashScheduleTest(unittest.TestCase):
    def test_boundaries_complete_one_cycle_before_any_pair_repeats(self):
        for group in run.GROUPS:
            with self.subTest(group=group):
                size = len(run.treatments(group))
                pairs = Counter(permutations(range(size), 2))
                rounds = 2 * len(pairs)
                seed = run.schedule_seed("large", 1, rounds)
                warmup, rows = run.schedule(rounds, seed, size)
                self.assertEqual(len(rows), rounds)
                self.assertCountEqual(warmup, range(size))
                edges = [(a[-1], b[0]) for a, b in pairwise([warmup, *rows])]
                self.assertEqual(Counter(edges[:len(pairs)]), pairs)
                self.assertEqual(Counter(edges[len(pairs):]), pairs)
                for i in range(0, rounds, size):
                    block = rows[i:i + size]
                    for column in zip(*block, strict=True):
                        self.assertCountEqual(column, range(size))
                    self.assertEqual(Counter(pair for row in block for pair in pairwise(row)), pairs)

    def test_openssl_capture_balances_all_transitions_and_replays_exact_positions(self):
        fixture = test_report.ReportTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.info["group"] = "openssl"
        fixture.info["binaries"] = {key: fixture.info["binaries"][key] for key in run.GROUPS["openssl"]}
        fixture.meta.write_text(json.dumps(fixture.info))
        fixture.args.rounds = None
        with patch.object(run, "vmhwm", side_effect=fixture.observe) as warmups:
            run.measure(fixture.args)
        run.report(fixture.args)
        data = json.loads(fixture.result.read_bytes())
        last = warmups.call_args.args[0]
        stream = [(last[0].name, last[-1])] + [(s["binary"], s["mode"]) for s in data["samples"]]
        pairs = permutations(run.treatments("openssl"), 2)
        self.assertEqual(Counter(pairwise(stream)), {pair: 4 for pair in pairs})

        # Swapping two complete rounds keeps all position counts balanced.
        for sample in data["samples"]:
            if sample["round"] < 2:
                sample["round"] = 1 - sample["round"]
        with self.assertRaisesRegex(ValueError, "scheduled position"):
            run.validate_sample_coverage(data)


if __name__ == "__main__":
    unittest.main()
