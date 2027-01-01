#!/usr/bin/env python3
"""Run new standard-library QQ fixtures directly with Stage 0 and Selfhost."""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import sys

if __package__:
    from .test_stdlib_inline import ROOT, check, check_linux
else:
    from test_stdlib_inline import ROOT, check, check_linux

FILES = (
    "tests/qq/map_fast_hash.qq",
    "tests/qq/dns_single_rr_compression.qq",
    "std/_fs_ofd_test.qq",
)
EXPECTED = Counter({
    (FILES[2], "OFD ranges exclude independent opens and survive unrelated closes"): 1,
    (FILES[0], "fast integer maps stay consistent across insertion and rehash"): 1,
    (FILES[0], "fast maps reuse tombstones after a full same-tag collision group"): 1,
    (FILES[0], "keyed integer maps disperse keys colliding under public fast hashing"): 1,
    (FILES[1], "SOA RNAME can point to MNAME in a questionless one-record response"): 1,
})
POOL_FILES = (
    "tests/qq/pool_close_race.qq",
    "tests/qq/par_rwlock.qq",
    "tests/qq/sync_chan_close.qq",
    "tests/qq/par_join_wake.qq",
)
POOL_LIFECYCLE = "std/_sync_pool_lifecycle_test.qq"
POOL_EXPECTED = Counter({
    (POOL_FILES[0], "Pool.close waits for a concurrent close caller"): 1,
    (POOL_FILES[0], "Pool zero value operations are inert"): 1,
    (POOL_FILES[0], "Pool.wait after close seal still waits for pending work"): 1,
    (POOL_FILES[1], "par.RwLock overlaps readers, excludes writers, and guards own the lock"): 1,
    (POOL_FILES[1], "a queued writer takes the lock before a later read guard"): 1,
    (POOL_FILES[2], "Chan closes rejected and unread values once"): 1,
    (POOL_FILES[2], "Chan closes unread values after slot reuse without closing a received owner"): 1,
    (POOL_FILES[3], "fork-join transfers an owned result during concurrent pool close"): 1,
    (POOL_FILES[3], "completed joins leave room for a job and later joins stay behind it"): 1,
    (POOL_FILES[3], "nested joins leave room for an ordinary job before the worker returns"): 1,
    (POOL_FILES[3], "join transfers an owned result after the pool closes during the second branch"): 1,
    (POOL_FILES[3], "join2 replaces both owners before returning"): 1,
    (POOL_FILES[3], "a zero-sized owner crosses a worker and drops once on discard or after join"): 1,
    (POOL_LIFECYCLE, "Pool.close wakes a submit blocked on a full queue"): 1,
    (POOL_LIFECYCLE, "Pool.close releases wait_flag callers"): 1,
    (POOL_LIFECYCLE, "Pool rejects new references and waits until both admitted callers leave"): 1,
    (POOL_LIFECYCLE, "Pool.wait covers admitted par_for fast paths"): 1,
    (POOL_LIFECYCLE, "late Pool.wait and close follow their own pool completion"): 1,
})
HTTP_FILES = ("tests/qq/http_head_transfer_encoding.qq", "std/_http_head.qq")
HTTP_EXPECTED = Counter({
    (HTTP_FILES[0], "HEAD and 304 validate transfer coding without content"): 1,
    (HTTP_FILES[0], "HEAD accepts extension and legacy transfer coding names"): 1,
    (HTTP_FILES[1], "Continue is a bare list member outside quoted expectation values"): 1,
})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target" / "release" / "qqc")
    parser.add_argument("--aarch64-pool", action="store_true",
                        help="require the Linux AArch64 run including Pool and Chan")
    args = parser.parse_args()
    base = (FILES, EXPECTED)
    pool = (FILES + POOL_FILES + (POOL_LIFECYCLE,), EXPECTED + POOL_EXPECTED)
    with_http = (pool[0] + HTTP_FILES, pool[1] + HTTP_EXPECTED)
    runs = ((args.qqc, "interp", False, *base),
            (args.qqc, "native", False, *with_http),
            (args.qq, "interp", True, *pool))
    for compiler, target, strict, files, expected in runs:
        count = check(compiler, target, strict, files, expected)
        print(f"PASS {compiler.name} {target} {count} fixtures", flush=True)
    required = ("x86_64-linux", "aarch64-linux") if args.aarch64_pool else ("x86_64-linux",)
    check_linux(args.qq, "fixtures", *with_http, required=required)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as error:
        print(f"FAIL {error}", file=sys.stderr)
        raise SystemExit(1)
