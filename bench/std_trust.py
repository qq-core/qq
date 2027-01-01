"""Count trust sites in std and compare named sites across checkouts.

Regions include trust arena. Implicit test trust and @zero_valid have separate columns.
Tests include test bodies and all declarations in *_test.qq.
"""

import argparse
from collections import Counter
import json
import os
import re
from pathlib import Path
import subprocess

from test_diagnostic_source_prose import lex

ROOT = Path(__file__).resolve().parents[1]
CORE = Path("std/_core_unsafe.qq")
TRUST = ("trust", "test_trust", "zero_valid")
KINDS = (*TRUST, "trust_arena", "uses_mem")
ARENA = re.compile(r"\s+arena\b")


def group(path, name):
    if name == "test" or path.endswith("_test.qq"):
        return "tests"
    if path == CORE.as_posix():
        return "core"
    return "library"


def check_regions(root, files, items):
    # Audit totals and entries can agree even when the same expression is missing from both.
    parsed = Counter((item["file"], item["line"], item["kind"]) for item in items
                     if item["kind"] in ("trust", "trust_arena"))
    source = Counter()
    for path in files:
        text = (root / path).read_text(encoding="utf-8")
        if "trust" not in text:
            continue
        for token in lex(text, ".qq"):
            if token[0] != "trust":
                continue
            line = text.count("\n", 0, token.start()) + 1
            kind = "trust_arena" if ARENA.match(text, token.end()) else "trust"
            source[path, line, kind] += 1
    if source != parsed:
        key = min((source - parsed) or (parsed - source))
        path, line, kind = key
        raise SystemExit(f"{root / path}:{line} {kind} count differs, source {source[key]}, audit {parsed[key]}")


def measure(qq, root):
    # List every module once, including modules unreachable from a particular application.
    files = sorted(f.relative_to(root).as_posix() for f in (root / "std").rglob("*.qq") if f.is_file())
    if not files:
        raise SystemExit(f"No qq modules in {root / 'std'}")
    run = subprocess.run(
        [qq, "audit", "--json", "--no-deps", *files],
        cwd=root,
        env={**os.environ, "QQ_STD": str(root / "std")},
        stdout=subprocess.PIPE,
        check=True,
    )
    report = json.loads(run.stdout)
    check_regions(root, files, report["items"])
    # A function can contain several regions on one line. Ignore unrelated line shifts.
    sites = Counter((r["file"], r["name"], r["kind"]) for r in report["items"] if r["kind"] in KINDS)
    counts = Counter()
    for (path, name, kind), n in sites.items():
        counts[group(path, name), kind] += n
        counts["total", kind] += n
    paths = {path for path, _, _ in sites}
    if report["files"] != len(files) or paths.difference(files):
        raise SystemExit(f"Incomplete audit for {root}")
    totals = {
        "trust": sum(counts["total", k] for k in TRUST),
        "trust_arena": counts["total", "trust_arena"],
        "uses_mem": counts["total", "uses_mem"],
    }
    for kind, count in totals.items():
        if report[kind] != count:
            raise SystemExit(f"{root} {kind} count differs, items {count}, audit {report[kind]}")
    core = root / CORE
    lines = len(core.read_bytes().splitlines()) if core.is_file() else 0
    print(f"{root}  {len(files)} modules  {lines} core lines")
    print("               regions    arenas  uses mem  test_trust  zero_valid")
    for label in ("library", "core", "tests", "total"):
        arenas = counts[label, "trust_arena"]
        regions = counts[label, "trust"] + arenas
        print(f"{label:12} {regions:9} {arenas:9} {counts[label, 'uses_mem']:9}"
              f" {counts[label, 'test_trust']:11} {counts[label, 'zero_valid']:11}")
    return sites


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq", help="Selfhost compiler for both checkouts")
    parser.add_argument("--before", type=Path, help="earlier checkout containing std/")
    parser.add_argument("root", type=Path, nargs="?", default=ROOT, help="checkout containing std/")
    args = parser.parse_args()
    qq = args.qq.resolve()
    previous = measure(qq, args.before.resolve()) if args.before else None
    current = measure(qq, args.root.resolve())
    if previous is not None:
        current.subtract(previous)
        for (path, name, kind), delta in sorted(current.items()):
            if delta:
                print(f"{delta:+4}  {kind:12}  {path}  {name}")


if __name__ == "__main__":
    main()
