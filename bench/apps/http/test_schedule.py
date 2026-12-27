"""Check the full HTTP grid without running any servers."""
from collections import Counter, defaultdict
from itertools import pairwise, permutations, product
import os
import sys
import unittest
from unittest.mock import patch

import audit_spread
import run


class ScheduleTest(unittest.TestCase):
    def test_selected_compiler_cannot_schedule_reference_only_build(self):
        argv = ["run.py", "build", "out", "--server-cpus", "0", "--load-cpus", "0", "--connections", "64"]
        with (patch.object(sys, "argv", argv), patch.dict(os.environ, {"QQ_BIN": "selected-qq"}),
              patch.object(run, "read", return_value={"arms": {"hyper": {}}}), patch.object(run, "verify"),
              patch.object(run, "hardware", side_effect=AssertionError("reference-only run reached setup"))):
            with self.assertRaisesRegex(ValueError, "requires a qq server in the build"):
                run.main()

    def test_default_balances_positions_and_predecessors_per_configuration(self):
        connections, workers = audit_spread.CONNECTIONS, [1, 2]
        for size in range(1, len(audit_spread.ARMS) + 1):
            with self.subTest(servers=size):
                names = audit_spread.ARMS[:size]
                rounds = run.default_rounds(names)
                self.assertGreaterEqual(rounds, 9)
                jobs = list(run.schedule(names, connections, workers, rounds))
                replay = audit_spread.schedule(names, rounds, workers)
                self.assertEqual([list(job) for job in jobs], list(replay))
                cells = defaultdict(lambda: [[] for _ in range(rounds)])
                for index, c, n, name in jobs:
                    cells[c, n][index].append(name)
                self.assertEqual(set(cells), set(product(connections, workers)))
                for rows in cells.values():
                    for row in rows:
                        self.assertCountEqual(row, names)
                    count = rounds // size
                    for position in zip(*rows, strict=True):
                        self.assertEqual(Counter(position), dict.fromkeys(names, count))
                    edges = Counter(pair for row in rows for pair in pairwise(row))
                    self.assertEqual(edges, dict.fromkeys(permutations(names, 2), count))

    def test_selected_grid_balances_rounds_and_matches_independent_replay(self):
        names = audit_spread.ARMS[:3]
        connections, workers = [512, 4096], [2]
        run.check_grid(connections, workers, [12, 13])
        rounds = run.default_rounds(names)
        jobs = list(run.schedule(names, connections, workers, rounds))
        self.assertEqual([list(job) for job in jobs], list(audit_spread.schedule(names, rounds, workers, connections)))
        self.assertEqual(Counter((c, n) for _, c, n, _ in jobs), {(c, 2): rounds * len(names) for c in connections})
        for c in connections:
            rows = [[name for r, k, _, name in jobs if (r, k) == (i, c)] for i in range(rounds)]
            for position in zip(*rows, strict=True):
                self.assertEqual(Counter(position), dict.fromkeys(names, rounds // len(names)))

    def test_saved_grid_rejects_noncanonical_or_unavailable_values(self):
        for connections, workers in (([], [1]), ([128], [1]), ([4096, 64], [1]),
                                     ([512, 512], [1]), ([512], [True]), ([512], [3])):
            with self.subTest(connections=connections, workers=workers):
                with self.assertRaisesRegex(ValueError, "selection"):
                    run.check_grid(connections, workers, [12, 13])


if __name__ == "__main__":
    unittest.main()
