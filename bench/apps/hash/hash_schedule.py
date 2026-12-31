"""Seeded Williams schedules for hash capture and replay."""
import hashlib
import random

from apps.interleave import even_blocks
from hash_references import GROUPS

MODES = ("--no-fsync", "--durable")


def treatments(group):
    if not isinstance(group, str) or group not in GROUPS:
        raise ValueError("invalid hash comparison group")
    return [(name, mode) for name in GROUPS[group] for mode in MODES]


def check_rounds(rounds, block):
    if type(rounds) is not int or rounds < 9 or block <= 0 or rounds % block:
        raise ValueError(f"rounds must be at least nine and a multiple of {block}")


def schedule_seed(variant, workers, rounds):
    return int(hashlib.sha256(f"qq-hash:{variant}:{workers}:{rounds}".encode()).hexdigest()[:16], 16)


def schedule_name(size):
    return f"Williams-{size}-v2"


def schedule(rounds, seed, size):
    """Return the separate warmup and the timed rows in execution order."""
    check_rounds(rounds, size)
    labels = list(range(size))
    random.Random(seed).shuffle(labels)
    return even_blocks(labels, rounds // size)
