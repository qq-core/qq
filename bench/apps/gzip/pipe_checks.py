"""Linux checks for gzip input fragments and output visibility before EOF."""

from contextlib import contextmanager
import gzip
import os
import random
import select
import subprocess


def _wait_for_reader(pipe):
    # A one-page Linux pipe has a single slot. It becomes writable when the reader has drained it.
    writable = select.poll()
    writable.register(pipe, select.POLLOUT)
    if writable.poll(30_000) != [(pipe.fileno(), select.POLLOUT)]:
        raise AssertionError("gzip input pipe closed or did not drain")


def short_read_cases():
    block = 65535
    plain = (bytes(range(256)) * 257)[:block + 2]
    yield "6", plain, (*range(0, block - 1, 4096), block - 1, len(plain))

    # A third block repeats the oldest 258 bytes still in the second block's window.
    blocks = random.Random(1).randbytes(2 * block)
    plain = blocks + blocks[-32768:][:258]
    # Short fragments cross the window edge and both block boundaries.
    offsets = (0, *range(1, len(plain), 4096), 32767, block - 1, 2 * block - 1, len(plain))
    yield "1", plain, sorted(offsets)


def write_fragments(pipe, fragments):
    for part in fragments:
        _wait_for_reader(pipe)
        if pipe.write(part) != len(part):
            raise AssertionError("gzip input fragment was not written in full")


@contextmanager
def _extract(binary, target, env):
    with subprocess.Popen([binary, "-d", "-", target], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=env, pipesize=1, bufsize=0) as child:
        try:
            with child.stdin as pipe:
                yield pipe, child.stdout
            if child.wait(timeout=30) or child.stdout.read() or child.stderr.read():
                raise AssertionError("unexpected gzip output or status after the last member")
        except BaseException:
            child.kill()
            raise


def check_open_pipe(binary, root, env):
    with _extract(binary, "-", env) as (pipe, output):
        readable = select.poll()
        readable.register(output, select.POLLIN)
        for plain in (b"one", b"two"):
            member = gzip.compress(plain, mtime=0)
            write_fragments(pipe, (member[:1], member[1:-7], member[-7:-1], member[-1:]))
            # The producer waits for the verified reply before sending another member or EOF.
            if not readable.poll(30_000) or output.read(len(plain)) != plain:
                raise AssertionError("gzip did not return the completed member on an open pipe")

    # Force the decoder to drain several blocks, then pause before the second trailer.
    target = root / "pending"
    target.write_bytes(b"previous")
    first = b"first member\n" * 10000
    last = gzip.compress(b"last", mtime=0)
    with target.open("rb") as previous:
        with _extract(binary, target, env) as (pipe, _):
            write_fragments(pipe, (gzip.compress(first, mtime=0), last[:1], last[1:-8]))
            _wait_for_reader(pipe)
            if not os.path.samefile(target, previous.fileno()) or target.read_bytes() != b"previous":
                raise AssertionError("gzip published output before the second trailer")
            write_fragments(pipe, (last[-8:],))
        if os.path.samefile(target, previous.fileno()) or previous.read() != b"previous":
            raise AssertionError("gzip did not replace the previous file atomically")
    if target.read_bytes() != first + b"last":
        raise AssertionError("gzip published incomplete output")
