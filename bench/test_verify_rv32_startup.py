#!/usr/bin/env python3
"""Replay verification for startup code that initializes one RV32 global."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner, unique_fields
from test_rv32_raw_entry import CHECKED_ADD, MAX, ROOT, STARTUP
from verify_receipts import build_probe, check_receipt_schema, replay_counts

TARGET = "riscv32-raw"


def initializer_data(raw: bytes) -> bytes:
    # A nonzero final instruction precedes the padding and the single zeroed uint slot.
    code_end = (len(raw.rstrip(b"\0")) + 3) & ~3
    if not code_end or ((code_end + 7) & ~7) + 8 != len(raw):
        raise ValueError("unexpected RV32 initializer data boundary")
    return raw[code_end:]


def check_initializer(compiler, probe, work, profile):
    source, image = work / "initializer.qq", work / "initializer.bin"
    plain, receipt = work / "initializer-plain.bin", work / "initializer.json"
    build = [compiler, "build", f"--{profile}", "--freestanding", "-t", TARGET, source]
    # Success, outer catch, and propagation from an argument evaluated before the call.
    for value in (41, 0, MAX):
        source.write_text(CHECKED_ADD + "\n" + STARTUP.format(value=value), encoding="utf-8")
        subprocess.run([*build, "--verify-output", "--receipt", receipt, "-o", image], check=True, timeout=30)
        raw = image.read_bytes()
        report = json.loads(receipt.read_bytes(), object_pairs_hook=unique_fields)
        check_receipt_schema(report, image, TARGET, True)
        if (report["release"] is not (profile == "release") or report["reachable_extern_count"]
                or report["verified_syscalls"] or report["verified_indirect_calls"]):
            raise ValueError(f"unexpected RV32 initializer receipt for {profile} with input {value:#x}")
        replay_counts(probe, TARGET, image, report, raw_data=initializer_data(raw))
        subprocess.run([*build, "-o", plain], check=True, timeout=30)
        if plain.read_bytes() != raw:
            raise ValueError(f"verification changed the {profile} RV32 initializer image for {value:#x}")
    print(f"PASS {profile} replayed three RV32 initializer receipts and matched ordinary images")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    os.environ["QQ_STD"] = str(ROOT / "std")
    with tempfile.TemporaryDirectory(prefix="qq-rv32-startup-receipts-") as name:
        tmp = Path(name)
        qq = args.qq.resolve()
        direct = direct_runner("x86_64-linux", ROOT) == ()
        probe = build_probe(qq, ROOT, tmp, os.environ, direct=direct)
        for profile in ("debug", "release"):
            check_initializer(qq, probe, tmp, profile)


if __name__ == "__main__":
    main()
