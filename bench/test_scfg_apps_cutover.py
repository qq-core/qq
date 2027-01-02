#!/usr/bin/env python3
"""Check SCFG coverage and paired diagnostics for the flagship programs and their imports."""
from argparse import ArgumentParser
from collections import Counter
import json
import os
from pathlib import Path
import subprocess

from safety_cfg_cutover import check_report, function_coverage, global_coverage, signature

ROOT = Path(__file__).resolve().parents[1]

# Remove each entry as its imported module or caller becomes clean. Other files must pass.
APPS = {
    "gzip/main": {},
    "hash/hash": {},
    "http/http": {},
    "reports/reports": {},
    "data/data": {},
    "rg/ignore": {},
    "rg/search": {},
    "stacks/stacks": {},
    "terrain/terrain": {},
}


def arguments(parser):
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    if os.path.samefile(args.stage0, args.selfhost):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    return (args.stage0.resolve(), args.selfhost.resolve()), args.std.resolve(), args


def check(binary, path, sdk, require_body=True):
    proc = subprocess.run(
        [binary, "check", "--no-cache", "--json", "--safety-cfg-cutover", path],
        cwd=ROOT, env=dict(os.environ, QQ_STD=str(sdk)), capture_output=True, text=True, timeout=90,
    )
    data = json.loads(proc.stdout)
    errors = check_report(data, proc.returncode, require_solver_work=require_body)
    marker = data["safety_cfg_cutover"]
    if not marker["frontend_ok"]:
        raise AssertionError((binary, path, "frontend rejected source before SCFG", errors[:3]))
    functions = function_coverage(marker, path, ROOT)
    if functions.keys() != global_coverage(marker, path, ROOT).keys():
        raise AssertionError((binary, path, "function and global coverage disagree on input files"))
    if require_body and not functions[path.resolve()][2]:
        raise AssertionError((binary, path, "no entry functions checked"))
    return marker, errors, functions


def check_pair(
    binaries, path, sdk, pending, *, require_body=True, imports_only=False,
    clean_bodies=(), generic_checks=None, caller_of=None, expected=(),
):
    """Bound findings and require checked bodies or concrete callers for selected sources."""
    path = path.resolve()
    limits = Counter()
    for name, codes in pending.items():
        file = sdk / (name + ".qq")
        for code, count in codes.items():
            limits[file.resolve(), code] = count
    left, right = (check(binary, path, sdk, require_body) for binary in binaries)
    marker, errors, functions = left
    if left != right and (marker != right[0] or signature(errors, ROOT) != signature(right[1], ROOT)):
        raise AssertionError((path, "Stage 0 and Selfhost cutover reports differ"))
    clean_bodies = {source.resolve() for source in clean_bodies}
    generic_checks = {source.resolve(): verify for source, verify in (generic_checks or {}).items()}
    uncounted = sorted(source for source in clean_bodies if not functions.get(source, (0, 0, 0))[2])
    if missing := [source for source in uncounted if source not in functions or source not in generic_checks]:
        raise AssertionError((path, "required sources have no checked bodies", missing))
    root_sdk = (ROOT / "std").resolve()
    if sdk != root_sdk and any(f.is_relative_to(root_sdk) and not f.is_relative_to(sdk) for f in functions):
        raise AssertionError((path, "coverage includes a different SDK"))
    # Per-file counts exclude instantiated templates and thunks.
    instances = marker["fns_checked"] - sum(row[2] for row in functions.values())
    if caller_of:
        module, bare = caller_of
        if module.resolve() not in functions or instances <= bare:
            raise AssertionError((path, "expected a new generic instantiation", module, bare, instances))
    # Compiler entry points can live outside the compiler source directory.
    compiler_src = ROOT / "selfhost/src"
    counts, local = Counter(), Counter()
    for row in errors:
        # SDK diagnostics use std/... even when the coverage table names an alternate SDK.
        file = Path(row["file"])
        source = (sdk / file.relative_to("std") if file.is_relative_to("std") else ROOT / file).resolve()
        if source not in functions:
            raise AssertionError((path, "uncovered diagnostic source", source))
        if expected and source == path:
            local[row["code"], row["line"], row["col"]] += 1
        elif not imports_only or source in clean_bodies or not source.is_relative_to(compiler_src):
            counts[source, row["code"]] += 1
    if local != Counter(expected):
        raise AssertionError((path, "unexpected caller diagnostics", local, expected))
    if counts - limits:
        raise AssertionError((path, "new cutover diagnostics", counts - limits))
    # A checked helper body does not cover a generic caller.
    for source in sorted(clean_bodies & generic_checks.keys()):
        generic_checks[source](binaries, sdk, source)
    return sum(counts.values()), instances


def check_apps(binaries, sdk):
    for target, pending in APPS.items():
        count, _ = check_pair(binaries, ROOT / "bench/apps" / (target + ".qq"), sdk, pending)
        print(f"{target} passed both stages with {count} remaining diagnostics")


if __name__ == "__main__":
    compilers, std, _ = arguments(ArgumentParser(description=__doc__))
    check_apps(compilers, std)
