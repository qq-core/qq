"""Count parsed trust regions in std and show per-function changes against another checkout.

Regions include trust arena. Tests include test bodies and all functions in *_test.qq.
Each remaining function belongs to the core module or the rest of the library.
"""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
CORE = Path("std/_core_unsafe.qq")
KINDS = ("trust", "trust_arena", "uses_mem")


def group(path, name):
    if name == "test" or path.endswith("_test.qq"):
        return "tests"
    if path == CORE.as_posix():
        return "core"
    return "library"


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
    # A function can contain several regions on one line. Ignore unrelated line shifts.
    sites = Counter((r["file"], r["name"], r["kind"]) for r in report["items"] if r["kind"] in KINDS)
    counts = Counter()
    for (path, name, kind), n in sites.items():
        counts[group(path, name), kind] += n
        counts["total", kind] += n
    paths = {path for path, _, _ in sites}
    if report["files"] != len(files) or paths.difference(files) or any(report[k] != counts["total", k] for k in KINDS):
        raise SystemExit(f"Incomplete audit for {root}")
    core = root / CORE
    lines = len(core.read_bytes().splitlines()) if core.is_file() else 0
    print(f"{root}  {len(files)} modules  {lines} core lines")
    print("               regions    arenas  uses mem")
    for label in ("library", "core", "tests", "total"):
        arenas = counts[label, "trust_arena"]
        regions = counts[label, "trust"] + arenas
        print(f"{label:12} {regions:9} {arenas:9} {counts[label, 'uses_mem']:9}")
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
