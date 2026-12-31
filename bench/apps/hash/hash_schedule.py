"""Seeded Williams schedules for hash capture and replay."""
import hashlib
import random

from apps.flagship import order
from hash_references import GROUPS

MODES = ("--no-fsync", "--durable")


def treatments(group):
    if not isinstance(group, str) or group not in GROUPS:
        raise ValueError("invalid hash comparison group")
    return [(name, mode) for name in GROUPS[group] for mode in MODES]


def check_rounds(rounds, block):
    if type(rounds) is not int or rounds < 9 or rounds % block:
        raise ValueError(f"rounds must be at least nine and a multiple of {block}")


def schedule_seed(variant, workers, rounds):
    return int(hashlib.sha256(f"qq-hash:{variant}:{workers}:{rounds}".encode()).hexdigest()[:16], 16)


def schedule_name(size):
    return f"Williams-{size}-v2"


def schedule(rounds, seed, size):
    """Return the separate warmup and the timed rows in execution order."""
    if size < 4 or size % 2:
        raise ValueError("expected an even number of at least four treatments")
    check_rounds(rounds, size)
    labels = list(range(size))
    random.Random(seed).shuffle(labels)
    half = size // 2
    # A Williams row ends half a square away from its start. Reverse the
    # second half except the last label in both the square and its row order.
    # For six treatments this gives starts 012345 and ends 435102.
    shifts = list(range(size))
    shifts[half:-1] = reversed(shifts[half:-1])

    def block(index):
        # Keep one label fixed. Among the rest, each nonzero difference
        # occurs at one boundary per block, including the incoming edge.
        # Stepping by half visits all rotations modulo size - 1.
        start = index * half % (size - 1)
        rotated = labels[start:-1] + labels[:start] + labels[-1:]
        square = [rotated[i] for i in shifts]
        return [order(square, i) for i in shifts]

    warmup = block(-1)[-1]
    rows = [row for index in range(rounds // size) for row in block(index)]
    return warmup, rows
