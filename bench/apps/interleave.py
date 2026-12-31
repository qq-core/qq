"""Interleave benchmark programs across round boundaries."""

from apps.flagship import order


def even_blocks(labels, count):
    """Return a warmup and complete Williams squares for an even group of at least four."""
    size = len(labels)
    if size < 4 or size % 2 or count < 1:
        raise ValueError("expected complete blocks with an even number of at least four treatments")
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
    rows = [row for index in range(count) for row in block(index)]
    return warmup, rows
