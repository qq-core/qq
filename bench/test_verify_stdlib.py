#!/usr/bin/env python3
"""Verify and execute portable standard library test drivers on Linux."""
import argparse
from collections import Counter
from pathlib import Path
import sys

from ci_regressions import expected_test_cases
from direct_linux import TARGETS
from test_stdlib_inline import ROOT, check, linux_runnable

# Keep the named cases when an inline driver moves tests into tests/qq.
MOVED_CASES = {
    "std/time.qq": ("time_rfc3339", (
        "RFC 3339 normalizes times, offsets, and fractions",
        "RFC 3339 rejects invalid dates, offsets, fractions, and trailing bytes",
        "RFC 3339 preserves instants with sub-minute UTC offsets",
    )),
    "std/ws.qq": ("ws_frames", (
        "ws encoder rejects invalid opcodes, control payloads, close codes, and text",
        "ws close status registry roundtrip",
        "ws close builder rejects invalid status and UTF-8",
        "ws split text survives empty continuations and interleaved control frames",
        "ws push_owned keeps complete payload storage and validates text across both push modes",
    )),
    "std/gzip.qq": ("gzip_decode", (
        "crc32, deflate inflate, and gzip",
        "DEFLATE and gzip append limits, member boundaries and rollback",
        "DEFLATE fixed and dynamic tables, short copies and exact limits",
    )),
}

# Keep each source's floor independent. Added tests in one module cannot replace missing tests in another.
# The report must match every current test name, including new tests above these minimums.
BATCHES = (
    ("std", dict(_cell_transfer_test=1, _map_transfer_test=1, _owner_transfer_test=2, box=2, cell=2,
                 collections=3, map=1, map_hash=2, mem=3, owned_map=3, sort=4, vec=2)),
    ("std", dict(math=1, math3d=4, gfx=4, ui=4, cli=7, web=2)),
    ("std", dict(_csv_scan=1, cookies=2, csv=1, encoding=5, html=6, json_builder=2, json_ext=1,
                 multipart=4, template=3, template_html=4, toml_idx=1, xml=4)),
    ("std", dict(_unicode_case=4, _unicode_grapheme=2, _unicode_nfc=2, unicode=8, path=6, url=4)),
    ("std", dict(_gzip_verify=1, _gzip_dynamic=10, _gzip_huff_enc=1, _gzip_match=3, _gzip_parse=2,
                 gzip=("empty dynamic blocks count toward small_blocks to cap pair-table churn",),
                 png=2, tar=4, zip=6, hpack=3)),
    ("std", dict(_zstd_block=3, _zstd_encode=1, _zstd_frame=1, _zstd_fse_enc=2,
                 _zstd_huff=1, _zstd_sequences=3, _zstd_xxh=1)),
    # test_stdlib_qq_fixtures already verifies _http_head on these targets.
    ("std", dict(http=1, _http_te=1, _url_host=1, dns=5, http_frame=6, http_host=3, http_wire=5, ws=2)),
    ("std", dict(rand=1, time=6, uuid=3, log=1, io=1, testing=1, fs=1, _fs_mkdir=1, fs_walk=1)),
    ("std", {"async": 1, "bufio": 3, "fs_ops": 2, "glob": 2, "kv": 1,
             "_sync_close": ("the largest open count cannot be mistaken for a drained gate",)}),
    ("tests/qq", dict(csv_core=2, math_ieee=2, owner_transfer=4, regex_semantics=1, template_render=3)),
    ("tests/qq", dict(deque_cap_probe=5, gfx_draw_list=1, owned_map_ordering=4, yaml_document=10)),
    ("tests/qq", dict(MOVED_CASES.values())),
)

# Exercise checked code generation in both profiles on these portable boundary cases.
BOUNDARY_CASES = {
    "std/_owned_buf_transfer_test.qq": (
        "adopt keeps the original allocation for each source type",
        "growing a borrowed buffer copies its prefix and transfers only the new allocation",
    ),
    "std/opt.qq": ("scalar exchange distinguishes absence and narrow payloads",),
    "tests/qq/time_unix_ns.qq": (
        "Unix nanoseconds round-trip signed endpoints and pre-epoch fractions",
        "Unix nanoseconds include offsets and reject adjacent overflow",
    ),
    "tests/qq/serde_core.qq": (
        "serde round trips nested records and rejects invalid input",
        "serde reads and replaces optional buffers",
        "serde json update is atomic on parse failure",
        "serde binary update is atomic on parse failure",
    ),
    "tests/qq/csv_field_scan.qq": (
        "csv field completion preserves empty, byte and CRLF boundaries",
        "csv field completion keeps mixed row reads aligned after short and quoted fields",
        "csv row delimiter cache follows changes between rows",
        "csv row delimiter cache follows field reads with a different delimiter",
        "csv streams strict integers from borrowed fields",
        "csv field delimiter cache follows mutable and digit delimiters",
    ),
}


def inventory():
    seen = set()
    batches = [({f"{directory}/{name}.qq": count for name, count in modules.items()}, False)
               for directory, modules in BATCHES]
    for minimum, dev in (*batches, (BOUNDARY_CASES, True)):
        sources = tuple(minimum)
        expected = expected_test_cases(sources)
        counts = Counter(path for path, _ in expected)
        for path, required in minimum.items():
            if path in seen:
                raise ValueError(f"duplicate verified driver {path}")
            if isinstance(required, int):
                if counts[path] < required:
                    raise ValueError(f"{path} has {counts[path]} distinct cases, expected at least {required}")
            elif missing := [name for name in required if (path, name) not in expected]:
                raise ValueError(f"{path} missing required cases {missing}")
            if path in MOVED_CASES:
                _, names = MOVED_CASES[path]
                if retained := [name for name in names if (path, name) in expected]:
                    raise ValueError(f"{path} still declares moved cases {retained}")
            seen.add(path)
        if any(count != 1 for count in expected.values()):
            raise ValueError(f"duplicate inline cases in {sources}")
        yield sources, expected, dev
    relocated_drivers = MOVED_CASES.keys() | {f"tests/qq/{name}.qq" for name, _ in MOVED_CASES.values()}
    if missing_drivers := relocated_drivers - seen:
        raise ValueError(f"missing verified drivers for moved cases {sorted(missing_drivers)}")
    if len(seen) < 85 + len(BOUNDARY_CASES):
        raise ValueError(f"incomplete std inventory with only {len(seen)} sources")


def owner_batch():
    # The middle file has tests but none match. Three inputs must yield two verified
    # drivers, with multiple cases per driver and gaps in the original test indices.
    channel, pool, par = sources = ("std/channel.qq", "std/sync_pool.qq", "std/par.qq")
    names = expected_test_cases(sources)
    chosen = Counter({case: count for case, count in names.items() if "owner" in case[1]})
    counts = Counter(path for path, _ in chosen)
    if counts[channel] < 2 or counts[par] < 2 or counts[pool] or not any(path == pool for path, _ in names):
        raise ValueError(f"expected owner transfers in channel and par only, got {counts}")
    if any(count != 1 for count in chosen.values()):
        raise ValueError(f"duplicate owner cases in {sources}")
    return ("-k", "owner", *sources), chosen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    args = parser.parse_args()
    batches = (*inventory(), (*owner_batch(), False))
    drivers = sum(len({path for path, _ in expected}) for _, expected, _ in batches)
    focus = [(selection, expected) for selection, expected, dev in batches if dev]
    dev_drivers = sum(len(selection) for selection, _ in focus)
    for target in TARGETS:
        if not linux_runnable(target):
            raise ValueError(f"missing native host or emulator for {target}")
        dev_count = sum(check(args.qq, target, False, selection, expected, verify=True, release=False)
                        for selection, expected in focus)
        print(f"PASS {target} {dev_count} std cases across {dev_drivers} verified dev drivers", flush=True)
        count = sum(check(args.qq, target, False, selection, expected, verify=True)
                    for selection, expected, _ in batches)
        print(f"PASS {target} {count} std cases across {drivers} verified drivers", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(f"FAIL {error}")
