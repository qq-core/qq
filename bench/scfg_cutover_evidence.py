#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Match completed static, runtime and fuzz reports for one compiler pair."""
import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
import stat

if __package__:
    from .direct_host import unique_fields
    from .scfg_cutover_report import GateError
else:
    from direct_host import unique_fields
    from scfg_cutover_report import GateError

STAGES = ("stage0", "selfhost")
PROJECT_FILES = ("qq.toml", "qq.lock")
SDK_FORMAT = "regular-tree-v1"
TARGET_COUNTS = ("exact", "delegated", "substituted", "unavailable")
COMPLETED_COUNTS = ("planned", "ordinary", "cutover")


def content_digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def path_mode(path):
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return 0
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise GateError(f"linked input path {path}")
    return info.st_mode


def tree_files(root):
    mode = path_mode(root)
    if not mode:
        return []
    require(stat.S_ISDIR(mode) and root.resolve() == root, f"not a regular input directory {root}")
    directories, files = [root], []
    while directories:
        for path in directories.pop().iterdir():
            mode = path_mode(path)
            if stat.S_ISDIR(mode):
                directories.append(path)
            elif stat.S_ISREG(mode):
                files.append(path)
            else:
                raise GateError(f"not a regular input file {path}")
    return files


def file_records(files, root):
    # Component order preserves the original Linux encoding on existing SDKs.
    files = sorted(files, key=lambda path: path.relative_to(root).parts)
    return [(path.relative_to(root).as_posix(), hashlib.sha256(path.read_bytes()).hexdigest())
            for path in files]


def sdk_digest(sdk):
    files = tree_files(sdk)
    return content_digest(file_records(files, sdk)) if files else None


def sdk_identity(path, sha256):
    return {"path": str(path), "sha256": sha256, "format": SDK_FORMAT}


def runtime_manifest(cases):
    return content_digest([asdict(case) for case in cases if case.kind == "run"])


def local_sdk_footprint(binaries, sdk, sdk_hash):
    """Validate executable-relative SDKs available when the fixtures clear QQ_STD."""
    # Match the search locations in cli/project.rs and Selfhost load.qq.
    seen = {sdk: sdk_hash}
    footprint = {}
    for stage, binary in binaries.items():
        found = footprint[stage] = []
        for depth, parent in enumerate(binary.parent.parents[:3], start=1):
            suffixes = ("std", "share/qq/std") if stage == "stage0" or depth == 1 else ("std",)
            for suffix in suffixes:
                candidate = parent / suffix
                if not stat.S_ISDIR(path_mode(candidate)) or not stat.S_ISREG(path_mode(candidate / "math.qq")):
                    continue
                if candidate not in seen:
                    seen[candidate] = sdk_digest(candidate)
                require(seen[candidate] == sdk_hash, f"{stage} executable-relative SDK differs at {candidate}")
                found.append((depth, suffix))
    return footprint


def static_manifest(root, cases, sdk_hash, local_sdks):
    """Fingerprint the matrix, repository source inputs and SDK footprint."""
    files = [path for tree in ("selfhost", "tests/qq") for path in tree_files(root / tree)
             if path.suffix == ".qq" or path.name in PROJECT_FILES]
    for parent in (root, root / "tests"):
        for name in PROJECT_FILES:
            path = parent / name
            mode = path_mode(path)
            if mode:
                require(stat.S_ISREG(mode), f"not a regular project file {path}")
                files.append(path)
    return content_digest({"matrix": [asdict(case) for case in cases],
                           "sources": file_records(files, root), "sdk_sha256": sdk_hash,
                           "local_sdk_footprint": local_sdks})


def require(condition, message):
    if not condition:
        raise GateError(message)


def field(data, key, label):
    require(isinstance(data, dict) and key in data, f"missing {label} {key}")
    return data[key]


def digest(data, key, label):
    value = field(data, key, label)
    require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value), f"invalid {label} {key}")
    return value


def input_identity(report, label, required):
    version = field(report, "version", label)
    require(type(version) is int and version == 1, f"unsupported {label} report version")
    require(field(report, "ok", label) is True and all(field(report, key, label) is True for key in required),
            f"{label} report does not verify its full scope")
    inputs = field(report, "inputs", label)
    compilers = field(inputs, "compilers", label)
    require(isinstance(compilers, dict) and set(compilers) == set(STAGES), f"invalid {label} compiler stages")
    hashes = {stage: digest(compilers[stage], "sha256", f"{label} {stage}") for stage in STAGES}
    require(len(set(hashes.values())) == len(STAGES), f"{label} compiler executables must be distinct")
    sdk = field(inputs, "sdk", label)
    sdk_hash = digest(sdk, "sha256", f"{label} SDK")
    require(field(sdk, "format", f"{label} SDK") == SDK_FORMAT, f"unsupported {label} SDK format")
    return hashes, sdk_hash


def count_group(data, keys, label):
    require(isinstance(data, dict) and set(data) == set(keys)
            and all(type(value) is int and value >= 0 for value in data.values()), f"invalid {label} counts")
    return data


def verify_runtime_targets(report):
    selected = field(report, "selected", "runtime")
    total = field(report, "total", "runtime")
    require(type(selected) is int and type(total) is int and selected == total > 0,
            "runtime report has incomplete fixture selection")
    coverage = field(report, "target_coverage", "runtime")
    completed = field(report, "completed", "runtime")
    for label, data in (("target coverage", coverage), ("completed", completed)):
        require(isinstance(data, dict) and set(data) == set(STAGES), f"invalid runtime {label} stages")
    profile_totals = {}
    for stage in STAGES:
        targets = count_group(coverage[stage], TARGET_COUNTS, f"runtime {stage} target coverage")
        modes = count_group(completed[stage], COMPLETED_COUNTS, f"runtime {stage} completed")
        require(targets["substituted"] == targets["unavailable"] == 0,
                f"runtime {stage} did not execute all requested targets")
        require(stage != "selfhost" or targets["delegated"] == 0, "runtime Selfhost delegated target execution")
        exact = targets["exact"]
        require(exact > 0 and all(count == exact for count in modes.values()),
                f"runtime {stage} completed counts differ from exact target count")
        # Each selected fixture plans at least one profile for each compiler.
        profile_totals[stage] = exact + targets["delegated"]
        require(profile_totals[stage] >= selected, f"runtime {stage} has fewer target profiles than selected fixtures")
    require(profile_totals["stage0"] == profile_totals["selfhost"], "runtime compiler target profile counts differ")


def match_reports(static, runtime, fuzz):
    compilers, sdk = input_identity(static, "static", ("static_gate_passed", "complete"))
    static_hash = digest(static, "static_manifest_sha256", "static")
    require(field(fuzz, "checker", "fuzz") == "scfg", "fuzz report did not use SCFG")
    reports = (("runtime", runtime, ("runtime_verified", "host_runtime_verified")),
               ("fuzz", fuzz, ("fuzz_verified", "full_campaign", "ordinary_parity_verified")))
    for label, report, required in reports:
        other_compilers, other_sdk = input_identity(report, label, required)
        require(other_compilers == compilers, f"{label} compiler hashes differ from the static report")
        require(other_sdk == sdk, f"{label} SDK hash differs from the static report")
    manifest = digest(static, "runtime_manifest_sha256", "static")
    require(digest(runtime, "manifest_sha256", "runtime") == manifest, "runtime fixture manifest differs")
    verify_runtime_targets(runtime)
    return {"version": 1, "cutover_ready": True, "compilers": compilers, "sdk_sha256": sdk,
            "runtime_manifest_sha256": manifest, "static_manifest_sha256": static_hash}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for phase in ("static", "runtime", "fuzz"):
        parser.add_argument("--" + phase, type=Path, required=True, help=f"{phase} report JSON")
    args = parser.parse_args(argv)
    try:
        paths = (args.static, args.runtime, args.fuzz)
        reports = [json.loads(path.read_bytes(), object_pairs_hook=unique_fields) for path in paths]
        result = match_reports(*reports)
    except (OSError, ValueError) as error:
        result = {"version": 1, "cutover_ready": False, "error": str(error)}
    print(json.dumps(result, sort_keys=True))
    return int(not result["cutover_ready"])


if __name__ == "__main__":
    raise SystemExit(main())
