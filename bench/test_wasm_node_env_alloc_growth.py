#!/usr/bin/env python3
"""Check complete environment reads when the guest memory is nearly full."""

import argparse
from pathlib import Path

from test_wasm_node_env import ROOT, SOURCE, check_environment, fixture_settings

LONG_VALUE = "界" * 21845 + "Z"
if len(LONG_VALUE.encode("utf-8")) != 65536:
    raise ValueError("large environment fixture must encode to 65536 bytes")
NEEDLE = ' assert(room.as_str()=="*")\n'
INSERT = (
    NEEDLE
    + ' large=os.env("QQ_TEST_WASM_ENV_LARGE") ?? ""\n'
    + ' assert(large.len==65536&&large[65535..]=="Z")\n'
    + ' for i..21845:\n'
    + '  assert(large[i*3..i*3+3]=="界")\n'
)
if SOURCE.count(NEEDLE) != 1:
    raise ValueError("expected exactly one allocation boundary insertion point")
EXTENDED_SOURCE = SOURCE.replace(NEEDLE, INSERT)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    settings = fixture_settings(QQ_TEST_WASM_ENV_LARGE=LONG_VALUE)
    check_environment(args.qq.resolve(), "env_alloc_growth", EXTENDED_SOURCE, settings)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
