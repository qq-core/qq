#!/usr/bin/env python3
"""Keep Clang statistics and header reports visible on native test builds."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from test_mod_cache_bundle import BUNDLE, EXTERN, LEFT, MANIFEST, RIGHT, ROOT, supported


def native_test(qq, root, case, flags=(), **driver):
    settings = dict(HOME=str(root), TMPDIR=str(root), QQ_CACHE_DIR=str(root / "cache"),
                    PATH="/usr/bin:/bin", QQ_STD=str(ROOT / "std"), LC_ALL="C")
    run = subprocess.run([qq, "test", "-t", "native", *flags, case], cwd=case.parent, capture_output=True,
                         env={**settings, **driver}, timeout=90)
    if run.returncode or run.stderr or b"1 passed" not in run.stdout:
        raise RuntimeError(run)


def exercise(qq, root, case, pattern, minimum):
    cache = root / "cache"
    reports = []
    report = root / "clang-stats.json"
    for mode in ("ordinary", "cold", "repeat"):
        flags = ("--no-cache",) if mode == "ordinary" else ()
        native_test(qq, root, case, flags, CC_PRINT_INTERNAL_STAT="1", CC_PRINT_INTERNAL_STAT_FILE=str(report))
        reports.append(report.read_bytes().count(b"\n}") if report.exists() else 0)
        report.unlink(missing_ok=True)
    records = len(list(cache.rglob(pattern)))
    if reports[0] < minimum or len(set(reports)) != 1 or records:
        raise RuntimeError(f"{pattern} reuse changed Clang statistics: reports={reports}, records={records}")
    print(f"PASS {pattern} builds preserve the Clang statistics report count ({reports[0]})")


def headers(qq, root, case):
    def records():
        return {p: p.stat().st_mtime_ns for p in (root / "cache").rglob("*.obj")}

    native_test(qq, root, case)
    initial = records()
    if len(initial) != len(BUNDLE):
        raise RuntimeError(f"expected {len(BUNDLE)} cached objects, found {len(initial)}")

    # The format can enable header reports even when CC_PRINT_HEADERS is unset.
    formats = (("textual", "none", b"/answer.h"), ("json", "only-direct-system", b'/left.c"'))
    for fmt, filtering, marker in formats:
        report = root / f"clang-headers-{fmt}"
        driver = dict(CC_PRINT_HEADERS_FORMAT=fmt, CC_PRINT_HEADERS_FILTERING=filtering,
                      CC_PRINT_HEADERS_FILE=str(report))
        for stage, flags in (("ordinary", ("--no-cache",)), ("first report", ()), ("warm cache", ())):
            native_test(qq, root, case, flags, **driver)
            if stage == "ordinary" and not report.is_file():
                print(f"SKIP Clang does not write {fmt} header reports")
                break
            if not report.is_file() or marker not in report.read_bytes():
                raise RuntimeError(f"{stage} lost the staged C source from the Clang {fmt} header report")
            report.unlink()
        else:
            print(f"PASS warm staged C builds preserve Clang {fmt} header reports")
    if records() != initial:
        raise RuntimeError("Clang header reporting changed the cached objects")


def bundle(qq, root):
    project = root / "project"
    (project / "other").mkdir(parents=True)
    (project / "qq.toml").write_text(MANIFEST.format(sources=json.dumps(BUNDLE)))
    (project / "answer.h").write_text("#define ANSWER 19\n")
    bodies = [LEFT.rstrip(), RIGHT.rstrip()]
    bodies.extend(f"int value{i}(void) {{ return {i}; }}" for i in range(len(BUNDLE) - len(bodies)))
    for name, body in zip(BUNDLE, bodies, strict=True):
        (project / name).write_text(body + "\n")
    case = project / "bundle_test.qq"
    case.write_text(EXTERN + 'test "links both objects": assert(l()+r()==42)\n')
    exercise(qq, root, case, "*.obj", len(BUNDLE))
    headers(qq, root, case)


def plain(qq, root):
    case = root / "plain_test.qq"
    case.write_text('test "builds a native executable": assert(20+22==42)\n')
    exercise(qq, root, case, "*.bin", 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not supported():
        print("SKIP Clang driver reporting requires x86-64 glibc Linux and system Clang")
        return
    with tempfile.TemporaryDirectory(prefix="qq_c_driver_stats_") as directory:
        root = Path(directory).resolve()
        for probe in (bundle, plain):
            case_root = root / probe.__name__
            case_root.mkdir()
            probe(args.qq.resolve(), case_root)


if __name__ == "__main__":
    main()
