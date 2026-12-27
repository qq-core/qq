"""Check the full HTTP grid without running any servers."""
from collections import Counter, defaultdict
from itertools import pairwise, permutations, product
import unittest

import audit_spread
import run


class ScheduleTest(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
