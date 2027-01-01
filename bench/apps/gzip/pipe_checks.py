"""Check gzip streams, redirected files and output visibility before EOF."""

from contextlib import contextmanager
from tempfile import TemporaryFile
import gzip
import os
import random
import select
import subprocess
import zlib

_BLOCK = 65535


def _wait_for_reader(pipe):
    # A one-page Linux pipe has a single slot. It becomes writable when the reader has drained it.
    writable = select.poll()
    writable.register(pipe, select.POLLOUT)
    if writable.poll(30_000) != [(pipe.fileno(), select.POLLOUT)]:
        raise AssertionError("gzip input pipe closed or did not drain")


def short_read_cases():
    plain = (bytes(range(256)) * 257)[:_BLOCK + 2]
    yield "6", plain, (*range(0, _BLOCK - 1, 4096), _BLOCK - 1, len(plain))

    # A third block repeats the oldest 258 bytes still in the second block's window.
    blocks = random.Random(1).randbytes(2 * _BLOCK)
    plain = blocks + blocks[-32768:][:258]
    # Short fragments cross the window edge and both block boundaries.
    offsets = (0, *range(1, len(plain), 4096), 32767, _BLOCK - 1, 2 * _BLOCK - 1, len(plain))
    yield "1", plain, offsets

    # Only the previous block contains a useful match for this random suffix.
    repeated = 30 * 1024
    plain = blocks[:_BLOCK] + blocks[_BLOCK - repeated:_BLOCK]
    yield "9", plain, (*range(0, len(plain), 4096), len(plain)), repeated


def _write_fragments(pipe, *fragments):
    for part in fragments:
        _wait_for_reader(pipe)
        if pipe.write(part) != len(part):
            raise AssertionError("gzip input fragment was not written in full")


def feed_encoder(pipe, output, plain, offsets):
    # The first byte after each block triggers its output. Once the next byte drains,
    # the synchronous encoder has finished writing the previous fragment.
    stops = range(_BLOCK + 2, len(plain) + 1, _BLOCK)
    offsets = sorted({*offsets, *stops, *(end - 1 for end in stops)})
    for start, end in zip(offsets, offsets[1:]):
        _write_fragments(pipe, plain[start:end])
        if end not in stops:
            continue
        _wait_for_reader(pipe)
        # Leave the child's output offset intact. The last DEFLATE code may be incomplete.
        fd = output.fileno()
        decoder = zlib.decompressobj(31)
        prefix = decoder.decompress(os.pread(fd, os.fstat(fd).st_size, 0))
        boundary = end - 2
        if decoder.eof or len(prefix) <= boundary - 32768 or not plain.startswith(prefix, 0, end):
            raise AssertionError(f"gzip did not emit an unfinished stream past byte {boundary - 32768} before EOF")


@contextmanager
def _extract(binary, target, env, stdout=subprocess.PIPE):
    with subprocess.Popen([binary, "-d", "-", target], stdin=subprocess.PIPE, stdout=stdout,
                          stderr=subprocess.PIPE, env=env, pipesize=1, bufsize=0) as child:
        try:
            with child.stdin as pipe:
                yield pipe, child.stdout
            if child.wait(timeout=30) or (child.stdout and child.stdout.read()) or child.stderr.read():
                raise AssertionError("unexpected gzip output or status after the last member")
        except BaseException:
            child.kill()
            raise


def _check_decode_progress(binary, root, env):
    # One member with two flush points. Let the reader fetch a byte of the next
    # block before inspecting the prefix, keeping the trailer out of reach.
    chunks = (b"first block\n" * 12000, b"second block\n" * 12000)
    encoder = zlib.compressobj(wbits=31)
    blocks = [encoder.compress(chunk) + encoder.flush(zlib.Z_SYNC_FLUSH) for chunk in chunks]
    blocks.append(encoder.flush())
    with TemporaryFile(dir=root) as output:
        with _extract(binary, "-", env, output) as (pipe, _):
            expected = b""
            pending = blocks[0]
            for i, chunk in enumerate(chunks, 1):
                _write_fragments(pipe, pending, blocks[i][:1])
                pending = blocks[i][1:]
                _wait_for_reader(pipe)
                expected += chunk
                prefix = os.pread(output.fileno(), len(expected) + 1, 0)
                # The decoder drains its 64 KiB window before requesting more input.
                if len(expected) - len(prefix) >= 65536 or not expected.startswith(prefix):
                    raise AssertionError(f"gzip did not stream block {i} before its member trailer")
            _write_fragments(pipe, pending)
        if os.pread(output.fileno(), len(expected) + 1, 0) != expected:
            raise AssertionError("gzip decoded an incomplete member")


def check_open_pipe(binary, root, env):
    _check_decode_progress(binary, root, env)
    with _extract(binary, "-", env) as (pipe, output):
        readable = select.poll()
        readable.register(output, select.POLLIN)
        for plain in (b"one", b"two"):
            member = gzip.compress(plain, mtime=0)
            _write_fragments(pipe, member[:1], member[1:-7], member[-7:-1], member[-1:])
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
            _write_fragments(pipe, gzip.compress(first, mtime=0), last[:1], last[1:-8])
            _wait_for_reader(pipe)
            if not os.path.samefile(target, previous.fileno()) or target.read_bytes() != b"previous":
                raise AssertionError("gzip published output before the second trailer")
            _write_fragments(pipe, last[-8:])
        if os.path.samefile(target, previous.fileno()) or previous.read() != b"previous":
            raise AssertionError("gzip did not replace the previous file atomically")
    if target.read_bytes() != first + b"last":
        raise AssertionError("gzip published incomplete output")


def check_stdout_aliases(command, root, env=None):
    from direct_host import OutputMismatch, require_output

    # A named output replaces a hard link. Appending to stdout writes the original file.
    archive, link = root / "redirect.gz", root / "redirect-link.gz"
    prefix = gzip.compress(b"skip", mtime=0)
    plain = b"redirected input"
    original = prefix + gzip.compress(plain, mtime=0)
    archive.write_bytes(original)
    os.link(archive, link)
    with archive.open("rb") as source, archive.open("ab") as output:
        for name in (link.name, "-"):
            if name == "-":
                # Only the open descriptors identify the input after both names disappear.
                archive.unlink()
                link.unlink()
                source.seek(len(prefix))
            for args in ([name, "-"], ["-d", name, "-"]):
                offset = source.tell()
                stdin = source if name == "-" else subprocess.DEVNULL
                done = subprocess.run([*command, *args], stdin=stdin, stdout=output, stderr=subprocess.PIPE,
                                      cwd=root, env=env, timeout=30)
                if done.returncode != 1 or done.stderr != b"qq-gzip: output aliases input\n":
                    raise OutputMismatch(f"stdout alias {args}", done.returncode, b"", done.stderr)
                if source.tell() != offset:
                    raise AssertionError(f"stdout alias consumed input: {args}")
        source.seek(0)
        if source.read() != original:
            raise AssertionError("stdout alias changed the input")
        # A distinct output must succeed from the caller's current offset.
        source.seek(len(prefix))
        with (root / "independent").open("w+b") as target:
            done = subprocess.run([*command, "-d", "-", "-"], stdin=source, stdout=target, stderr=subprocess.PIPE,
                                  cwd=root, env=env, timeout=30)
            target.seek(0)
            require_output("redirected extraction", done.returncode, target.read(), done.stderr, plain)
