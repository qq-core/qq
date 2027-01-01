"""Exercise every legal DEFLATE distance and length with one fixed-code stream."""

import os
from pathlib import Path
import random
import struct
import subprocess
import tempfile
import zlib

from direct_host import build_verified, direct_runner, source_facts
from direct_linux import TARGETS

ROOT = Path(__file__).resolve().parents[1]


def slots(count, repeat):
    # Each extra-bit width repeats for four length codes or two distance codes.
    result = []
    for code in range(count):
        extra = max(0, code // repeat - 1)
        result.extend((code, value, extra) for value in range(1 << extra))
    return result


def stream():
    rng = random.Random(1951)
    history = rng.randbytes(32768)
    plain = bytearray(history)
    # A nonfinal stored block supplies the full window for the very first match.
    raw = bytearray(struct.pack("<BHH", 0, 32768, 32767) + history)
    lengths = slots(28, 4)
    lengths[-1] = (28, 0, 0)  # 258 has its own symbol, 285.
    distances = slots(30, 2)
    bits, used = 3, 3  # Final fixed-code block.

    def put(value, width):
        nonlocal bits, used
        bits |= value << used
        used += width
        while used >= 8:
            raw.append(bits & 255)
            bits >>= 8
            used -= 8

    def code(value, width):
        # RFC 1951 sends codes most significant bit first and extra bits least significant first.
        put(int(f"{value:0{width}b}"[::-1], 2), width)

    # Repeat the first match after the window rolls over. An odd stride visits every length.
    for i in range(32769):
        distance = 32768 - i % 32768
        length = 258 - (73 * i) % 256
        index, value, width = lengths[length - 3]
        if index < 23:
            code(index + 1, 7)
        else:
            code(index + 169, 8)
        put(value, width)
        index, value, width = distances[distance - 1]
        code(index, 5)
        put(value, width)

        start = len(plain) - distance
        source = plain[start:start + length]
        plain.extend((source * ((length + distance - 1) // distance))[:length])
        literal = rng.randrange(256)
        plain.append(literal)
        if literal < 144:
            code(literal + 48, 8)
        else:
            code(literal + 256, 9)

    code(0, 7)
    if used:
        raw.append(bits)
    reader = zlib.decompressobj(-15)
    if reader.decompress(raw) + reader.flush() != plain or not reader.eof or reader.unused_data:
        raise ValueError("fixed-code reference differs from zlib")
    return raw, plain


def check_distances(qqc, qq):
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    source = ROOT / "bench/fixtures/gzip_distances.qq"
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory).resolve()
        inputs = (folder / "raw", folder / "expected")
        for path, data in zip(inputs, stream()):
            path.write_bytes(data)
        native = folder / "native"
        subprocess.run([Path(qqc).resolve(), "build", "--release", "-t", "native", "-o", native, source],
                       cwd=ROOT, env=env, check=True, timeout=60)
        subprocess.run([native, *inputs], cwd=ROOT, check=True, timeout=30)
        facts = None
        for target in TARGETS:
            runner = direct_runner(target, ROOT)
            if runner is None:
                raise ValueError(f"missing runner for {target}")
            binary = folder / target
            receipt = build_verified(Path(qq).resolve(), target, source, binary, "--release",
                                     cwd=ROOT, env=env)
            facts = source_facts(receipt, facts, source, target)
            subprocess.run([*runner, binary, *inputs], cwd=ROOT, check=True, timeout=30)
    print("PASS DEFLATE distances 1 through 32768 and lengths 3 through 258", flush=True)
