#!/usr/bin/env python3
"""Check that audit grants use fresh semantic checks and distinct graph keys."""
import argparse
import json
from pathlib import Path
import platform
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if sys.platform != "linux" or platform.machine() != "x86_64":
        print("SKIP checked audit cache test requires x86-64 Linux")
        return
    with tempfile.TemporaryDirectory(prefix="qq_cache_audit_") as tmp:
        root = Path(tmp).resolve()
        cache = root / "cache"
        cache.mkdir(mode=0o700)
        records = cache / "v2/qq"
        (cache / "v2").mkdir(mode=0o700)
        records.mkdir(mode=0o700)
        existing = records / "other.graph"
        existing.write_bytes(b"another project")
        settings = {"HOME": tmp, "TMPDIR": tmp, "QQ_STD": str(ROOT / "std"), "QQ_CACHE_DIR": str(cache)}
        source = ROOT / "selfhost/src/mod_cache_audit_test.qq"
        cmd = [args.qq.resolve(), "test", "--json", "--release", "--no-cache", "-t", "x86_64-linux", source]
        run = subprocess.run(cmd, cwd=root, env=settings, capture_output=True, timeout=75)
        if run.returncode != 0 or json.loads(run.stdout)["passed"] != 2:
            raise AssertionError(run)
        if existing.read_bytes() != b"another project":
            raise AssertionError("an unrelated graph changed")
        # Linux must exercise publication even if the driver's capability probe changes.
        added = sorted(p.suffix for p in cache.rglob("*") if p.is_file() and p != existing)
        if added != [".graph", ".qmi"]:
            raise AssertionError(f"expected one checked graph and one module record, got {added}")
        print("PASS audit graph identity and uncached checks")


if __name__ == "__main__":
    main()
