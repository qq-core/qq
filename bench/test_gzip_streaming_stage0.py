#!/usr/bin/env python3
"""Run gzip streaming fixtures through Stage 0 C11 and verified Linux drivers."""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import subprocess
import sys

from direct_linux import TARGETS
from gzip_distances import check_distances
from test_stdlib_inline import check, check_linux

ROOT = Path(__file__).resolve().parents[1]
SOURCES = (
    "tests/qq/gzip_dynamic.qq",
    "tests/qq/gzip_stream_decode.qq",
    "tests/qq/gzip_verify.qq",
    "std/_gzip_dynamic.qq",
    "std/_gzip_huff_enc.qq",
    "std/_gzip_match.qq",
    "std/_gzip_parse.qq",
)
EXPECTED = Counter({
    ("std/_gzip_dynamic.qq", "level nine finds the longer match after two literals"): 1,
    ("std/_gzip_dynamic.qq", "level nine checks an overlapping run before the suffix"): 1,
    ("std/_gzip_dynamic.qq", "gzip ignores a head one byte beyond the retained window"): 1,
    ("std/_gzip_huff_enc.qq", "canonical gzip code order at the bounded histogram thresholds"): 1,
    ("std/_gzip_match.qq", "level nine finds a rare suffix behind a full chain of equal prefixes"): 1,
    ("std/_gzip_match.qq", "gzip saved lookahead verifies overlapping sources across a ring wrap"): 1,
    ("std/_gzip_match.qq", "gzip four-byte search shifts to the end of a run across the scan frontier"): 1,
    ("std/_gzip_match.qq", "gzip fast matches reject short collisions and stop at the first unequal byte"): 1,
    ("std/_gzip_parse.qq", "gzip shallow lookahead uses only a scanned suffix"): 1,
    ("std/_gzip_parse.qq", "gzip deep lookahead carries its token across a scan refill"): 1,
    ("std/_gzip_parse.qq", "gzip saved suffix enforces the warm window at an exact match limit"): 1,
    ("std/_gzip_parse.qq", "gzip matches absorb literals within the block, window and length limits"): 1,
    ("std/_gzip_parse.qq", "a deferred match stays at its query position during a literal run"): 1,
    ("std/_gzip_match.qq", "gzip scan word groups agree with scalar insertion over short slices"): 1,
    ("std/_gzip_match.qq", "gzip scan word groups preserve colliding links across a ring wrap"): 1,
    ("std/_gzip_match.qq", "gzip prescan recovers the shifted head at its frontier"): 1,
    ("std/_gzip_match.qq", "gzip scanned chains keep the exact window predecessor across ring wrap"): 1,
    ("std/_gzip_huff_enc.qq", "length-limited canonical Huffman code construction"): 1,
    ("std/_gzip_dynamic.qq", "RFC 1951 maps lengths 257 and 258 to symbols 284 and 285"): 1,
    ("std/_gzip_match.qq", "full-window suffix lookup finds runs hidden by repeated prefixes"): 1,
    ("std/_gzip_dynamic.qq", "gzip rare position rebase keeps active and stale hash references valid"): 1,
    ("std/_gzip_dynamic.qq", "gzip rebase keeps a live hash-chain link searchable"): 1,
    ("std/_gzip_dynamic.qq", "gzip scan ring rebase keeps upper links at their existing slots"): 1,
    ("std/_gzip_dynamic.qq", "gzip table growth rebuilds a live upper-bucket chain across ring wrap"): 1,
    ("std/_gzip_dynamic.qq", "gzip table growth follows collisions only before the final block"): 1,
    ("std/_gzip_dynamic.qq", "gzip level-one refill retains exact window-distance matches"): 1,
    ("std/_gzip_parse.qq", "gzip sparse probes keep the exact window predecessor across a ring wrap"): 1,
    ("std/_gzip_parse.qq", "gzip key changes preserve the oldest window match and short flush history"): 1,
    ("std/_gzip_parse.qq", "gzip saved lookahead commits both literals only when the delayed match wins"): 1,
    ("std/_gzip_parse.qq", "gzip writes incomplete triple tails while preserving complete history keys"): 1,
    ("std/_gzip_parse.qq", "gzip checks the last complete triple and emits remaining literals only once"): 1,
    ("tests/qq/gzip_stream_decode.qq", "gzip streaming decode writes concatenated members across short reads"): 1,
    ("tests/qq/gzip_stream_decode.qq", "gzip streaming decode retains full match history across output drains"): 1,
    ("tests/qq/gzip_stream_decode.qq", "gzip streaming decode checks the final CRC and ISIZE before writing the tail"): 1,
    ("tests/qq/gzip_stream_decode.qq", "gzip streaming decode shares one output budget and skips empty writes"): 1,
    ("tests/qq/gzip_stream_decode.qq", "gzip streaming decode stops on a partial write or a reader error"): 1,
    ("tests/qq/gzip_dynamic.qq", "dynamic Huffman level profiles pass the independent decoder"): 1,
    ("tests/qq/gzip_dynamic.qq", "one-shot gzip uses dynamic Huffman and retains a one-byte final block"): 1,
    ("tests/qq/gzip_dynamic.qq", "streaming gzip retains history at level 1"): 1,
    ("tests/qq/gzip_dynamic.qq", "streaming gzip retains history at level 6"): 1,
    ("tests/qq/gzip_dynamic.qq", "streaming gzip retains history at level 9"): 1,
    ("tests/qq/gzip_dynamic.qq", "streaming dynamic block hashes matches across the history boundary"): 1,
    ("tests/qq/gzip_dynamic.qq", "dynamic RFC 1951 chunks and concatenated RFC 1952 members decode"): 1,
    ("tests/qq/gzip_dynamic.qq", "level profiles avoid dynamic coding for seeded high-entropy input"): 1,
    ("tests/qq/gzip_dynamic.qq", "level profiles affect inputs above the fixed chunk size"): 1,
    ("tests/qq/gzip_dynamic.qq", "lazy match emits only one current-position chain link"): 1,
    ("tests/qq/gzip_dynamic.qq", "lazy lookahead includes the current position for a longer overlap"): 1,
    ("tests/qq/gzip_verify.qq", "gzip verifier enforces a single budget across members and resets match history"): 1,
    ("tests/qq/gzip_verify.qq", "gzip verifier checks optional fields and a split header checksum"): 1,
    ("tests/qq/gzip_verify.qq", "gzip verifier retains all 32768 history bytes across stored and fixed blocks"): 1,
    ("tests/qq/gzip_verify.qq", "gzip verifier resumes inside one dynamic block through multiple output flushes"): 1,
    (
        "tests/qq/gzip_verify.qq",
        "gzip verifier preserves partial literal bits at input refill and then aligns a stored block",
    ): 1,
    ("std/_gzip_match.qq", "gzip match length covers each byte around word boundaries"): 1,
    ("tests/qq/gzip_verify.qq", "single gzip member accepts exact output limits including zero"): 1,
    ("tests/qq/gzip_verify.qq", "single gzip member rejects every suffix before processing another member"): 1,
    ("tests/qq/gzip_verify.qq", "single gzip member preserves first-member errors with a suffix"): 1,
    ("tests/qq/gzip_verify.qq", "single gzip append restores the prefix after a suffix, limit or checksum error"): 1,
})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    count = check(args.qqc, "native", False, SOURCES, EXPECTED)
    print(f"PASS Stage 0 native C11 {count} gzip streaming cases", flush=True)
    check_linux(args.qq, "gzip streaming cases", SOURCES, EXPECTED, required=TARGETS)
    check_distances(args.qqc, args.qq)
    subprocess.run(
        [sys.executable, "bench/apps/gzip/test_cli.py", "--qq-bin", str(args.qq.resolve()), "--verify-output"],
        cwd=ROOT, check=True, timeout=90,
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"FAIL {error}", file=sys.stderr)
        raise SystemExit(1)
