#!/usr/bin/env python3
"""Keep Clang statistics visible on every native test build."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from test_mod_cache_bundle import BUNDLE, EXTERN, MANIFEST, ROOT, supported


def exercise(qq, root, case, pattern, minimum):
    cache = root / "cache"
    reports = []
    options = dict(HOME=str(root), TMPDIR=str(root), QQ_CACHE_DIR=str(cache), PATH="/usr/bin:/bin",
                   QQ_STD=str(ROOT / "std"), LC_ALL="C", CC_PRINT_INTERNAL_STAT="1")
    report = root / "clang-stats.json"
    for mode in ("ordinary", "cold", "repeat"):
        flags = ["--no-cache"] if mode == "ordinary" else []
        run = subprocess.run([qq, "test", "-t", "native", *flags, case], cwd=root, capture_output=True,
                             env={**options, "CC_PRINT_INTERNAL_STAT_FILE": str(report)}, timeout=90)
        if run.returncode or run.stderr or b"1 passed" not in run.stdout:
            raise RuntimeError(run)
        reports.append(report.read_bytes().count(b"\n}") if report.exists() else 0)
        report.unlink(missing_ok=True)
    records = len(list(cache.rglob(pattern)))
    if reports[0] < minimum or len(set(reports)) != 1 or records:
        raise RuntimeError(f"{pattern} reuse changed Clang statistics: reports={reports}, records={records}")
    print(f"PASS {pattern} builds preserve the Clang statistics report count ({reports[0]})")


def bundle(qq, root):
    (root / "other").mkdir()
    (root / "qq.toml").write_text(MANIFEST.format(sources=json.dumps(BUNDLE)))
    bodies = ["int left(void) { return 19; }", "int right(void) { return 23; }"]
    bodies.extend(f"int value{i}(void) {{ return {i}; }}" for i in range(len(BUNDLE) - len(bodies)))
    for name, body in zip(BUNDLE, bodies, strict=True):
        (root / name).write_text(body + "\n")
    case = root / "bundle_test.qq"
    case.write_text(EXTERN + 'test "links both objects": assert(l()+r()==42)\n')
    exercise(qq, root, case, "*.obj", len(BUNDLE))


def plain(qq, root):
    case = root / "plain_test.qq"
    case.write_text('test "builds a native executable": assert(20+22==42)\n')
    exercise(qq, root, case, "*.bin", 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not supported():
        print("SKIP the Clang statistics test requires x86-64 glibc Linux and system Clang")
        return
    with tempfile.TemporaryDirectory(prefix="qq_c_driver_stats_") as directory:
        root = Path(directory).resolve()
        for probe in (bundle, plain):
            case_root = root / probe.__name__
            case_root.mkdir()
            probe(args.qq.resolve(), case_root)


if __name__ == "__main__":
    main()
