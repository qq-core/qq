"""Reconstruct each HTTP batch directly from the seed and round index."""

from collections import Counter, deque
from math import gcd
import random

CONNECTIONS = [64, 512, 4096]


def row(names, iteration):
    size = len(names)
    half = size // 2
    block, offset = divmod(iteration, size)
    ring = deque(names)
    flip = False
    if size > 2 and size % 2:
        steps = [i for i in range(half + 1, size) if gcd(i, size) == 1]
        offset *= steps[block // 2 % len(steps)]
        flip = block % 2 == 1
        if flip:
            offset = -offset - half
    elif size > 2:
        # Relabel the first size - 1 servers and reverse the same range
        # in the row sequence as in the label sequence.
        indices = list(range(size))
        indices[half:-1] = reversed(indices[half:-1])
        offset = indices[offset]
        ring = deque(names[(i + block * half) % (size - 1)] for i in indices[:-1])
        ring.append(names[-1])
    ring.rotate(-offset)
    sequence = []
    while ring:
        sequence.append(ring.popleft() if len(sequence) % 2 == 0 else ring.pop())
    return sequence[::-1] if flip else sequence


def schedule(names, rounds, workers, connections=CONNECTIONS):
    rng = random.Random(20261224)
    cells = [(c, w) for c in connections for w in workers]
    orders = {cell: rng.sample(names, len(names)) for cell in cells}
    last = None
    edges = Counter()
    for iteration in range(rounds):
        rng.shuffle(cells)
        groups = [(c, n, row(orders[c, n], iteration)) for c, n in cells]
        while groups:
            index = 0
            if len(names) > 2:
                _, _, index = min((seq[0] == last, edges[last, seq[0]], j)
                                  for j, (_, _, seq) in enumerate(groups))
            c, n, sequence = groups.pop(index)
            edges[last, sequence[0]] += 1
            last = sequence[-1]
            for name in sequence:
                yield [iteration, c, n, name]
