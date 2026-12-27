#!/usr/bin/env python3
"""Verify and execute the release test drivers for portable standard library modules on Linux."""
import argparse
from collections import Counter
from pathlib import Path
import sys

from ci_regressions import expected_test_cases
from direct_linux import TARGETS
from test_stdlib_inline import ROOT, check, linux_runnable

# Keep each source's floor independent. Added tests in one module cannot replace missing tests in another.
# The report must match every current test name, including new tests above these minimums.
BATCHES = (
    ("std", dict(_map_transfer_test=1, box=3, cell=2, collections=3, map=1, map_hash=2,
                 mem=3, owned_map=3, sort=4, vec=2)),
    ("std", dict(math=1, math3d=4, gfx=4, ui=4, cli=7)),
    ("std", dict(_csv_scan=1, cookies=2, csv=1, encoding=5, html=6, json_builder=2, json_ext=1,
                 multipart=4, template=3, template_html=4, toml_idx=1, xml=4)),
    ("std", dict(_unicode_case=4, _unicode_grapheme=2, _unicode_nfc=2, unicode=8, path=6, url=4)),
    ("std", dict(_deflate_zlib=1, _gzip_huff_enc=1, _zstd_block=3, _zstd_xxh=1, _zstd_sequences=3,
                 gzip=4, png=2, tar=4, zip=6, hpack=3)),
    ("tests/qq", dict(csv_core=2, math_ieee=2, regex_semantics=1, template_render=3)),
    ("tests/qq", dict(deque_cap_probe=5, gfx_draw_list=1, owned_map_ordering=4, yaml_document=10)),
)


def inventory():
    seen = set()
    for directory, modules in BATCHES:
        minimum = {f"{directory}/{name}.qq": count for name, count in modules.items()}
        sources = tuple(minimum)
        expected = expected_test_cases(sources)
        counts = Counter(path for path, _ in expected)
        for path, floor in minimum.items():
            if path in seen:
                raise ValueError(f"duplicate verified driver {path}")
            if counts[path] < floor:
                raise ValueError(f"{path} has {counts[path]} distinct cases, expected at least {floor}")
            seen.add(path)
        if any(count != 1 for count in expected.values()):
            raise ValueError(f"duplicate inline cases in {sources}")
        yield sources, expected
    if len(seen) < 51:
        raise ValueError(f"incomplete std inventory with only {len(seen)} sources")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    args = parser.parse_args()
    batches = tuple(inventory())
    for target in TARGETS:
        if not linux_runnable(target):
            raise ValueError(f"missing native host or emulator for {target}")
        count = sum(check(args.qq, target, False, sources, expected, verify=True)
                    for sources, expected in batches)
        print(f"PASS {target} {count} std cases with --verify-output", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(f"FAIL {error}")
