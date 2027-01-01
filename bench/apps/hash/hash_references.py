"""Verify and copy reusable hash comparison executables."""
import re
import shutil
from hashlib import sha256
from pathlib import Path

from hash_build import GO_DRIVER, portable_command, reference_command, reference_environment, runtime_libraries
from hash_report import digest, parse_record
from apps.release import GO_TARGET_DEFAULTS

REFERENCE_MANIFEST = "reference-build.json"
REUSE_SOURCE = "bench/apps/hash/hash_references.py"
INPUTS = {
    "c": ("hash.c",),
    "go": ("hash.go",),
    "rust": ("rust/hash.rs", "rust/Cargo.toml", "rust/Cargo.lock"),
    "zig-fast": ("hash.zig",),
    "zig-safe": ("hash.zig",),
    "blood": ("hash.blood", "package.blood"),
}
GROUPS = {
    "full": ("qq", *INPUTS), "openssl": ("qq", "c"),
    "go": ("qq", "c", "go"), "rust": ("qq", "c", "rust"),
    "rust-go": ("qq", "c", "go", "rust"),
}
NATIVE = {"c", "rust", "zig-fast", "zig-safe"}
BUILD_ENV = {"go_environment", "cargo_environment", "cargo_incremental"}


def _hex(value, lengths=(64,)):
    return isinstance(value, str) and len(value) in lengths and re.fullmatch(r"[0-9a-f]+", value) is not None


def _positive(value):
    return type(value) is int and value > 0


def valid_library_records(libraries):
    return isinstance(libraries, dict) and all(
        isinstance(name, str) and name and isinstance(row, dict) and set(row) == {"sha256", "bytes"}
        and _hex(row["sha256"]) and _positive(row["bytes"])
        for name, row in libraries.items()
    )


def _path(work, *parts):
    if work.is_symlink():
        raise ValueError(f"symlink in reference path: {work}")
    path = work.resolve()
    for part in parts:
        if part in ("", ".", "..") or Path(part).name != part:
            raise ValueError(f"invalid reference path component: {part}")
        path = path / part
        if path.is_symlink():
            raise ValueError(f"symlink in reference path: {path}")
    return path


def _read_manifest(path):
    if not path.is_file():
        raise ValueError(f"missing reference manifest: {path}")
    return path.read_bytes()


def _programs(info):
    group = info.get("group", "full") if isinstance(info, dict) else None
    programs = GROUPS.get(group) if isinstance(group, str) else None
    rows = info.get("binaries") if programs else None
    if (not isinstance(rows, dict) or set(rows) != set(programs)
            or any(not isinstance(row, dict) for row in rows.values())):
        raise ValueError("reference donor binary set mismatch")
    if "reference_build" in rows["qq"] or rows["qq"].get("reused", False) is not False:
        raise ValueError("qq must have its own build receipt")
    seen = {}
    for name in programs:
        identity = rows[name].get("sha256")
        if not _hex(identity):
            raise ValueError(f"invalid executable digest for {name}")
        previous = seen.setdefault(identity, name)
        if previous != name:
            raise ValueError(f"{previous} and {name} use the same executable")
    return programs


def _host_id(host, field):
    value = host.get(field) if isinstance(host, dict) else None
    if not isinstance(value, str) or not value.strip() or value.strip().casefold() in {"unavailable", "unknown"}:
        return None
    return value


def _check_host(donor, current, names):
    machine = _host_id(donor, "machine")
    if machine is None or machine != _host_id(current, "machine"):
        raise ValueError("reference architecture does not match this host")
    if NATIVE.intersection(names):
        cpu = _host_id(donor, "cpu_model")
        if cpu is None or cpu != _host_id(current, "cpu_model"):
            raise ValueError("native reference CPU model does not match this host or is unavailable")


def _check_origin(origin, host, name):
    fields = {"prepared_sha256", "base", "host", "build_cpus", "build_ns"}
    if not isinstance(origin, dict) or set(origin) != fields:
        raise ValueError(f"invalid reference origin for {name}")
    cpus, origin_host = origin["build_cpus"], origin["host"]
    if (not _hex(origin["prepared_sha256"]) or not _positive(origin["build_ns"])
            or (origin["base"] is not None and not _hex(origin["base"], (40, 64)))
            or not isinstance(cpus, list) or not cpus or any(type(cpu) is not int or cpu < 0 for cpu in cpus)
            or cpus != sorted(set(cpus)) or _host_id(origin_host, "system") is None):
        raise ValueError(f"invalid reference origin for {name}")
    versions, tools = origin_host.get("versions"), origin_host.get("tools")
    if (not isinstance(versions, dict) or any(not isinstance(v, str) or not v for v in versions.values())
            or not isinstance(tools, dict) or any(not isinstance(tool, dict) or set(tool) != {"name", "sha256"}
                or not isinstance(tool["name"], str) or not tool["name"] or not _hex(tool["sha256"])
                for tool in tools.values())
            or ("runtime_settings_sha256" in origin_host and not _hex(origin_host["runtime_settings_sha256"]))):
        raise ValueError(f"invalid reference origin host for {name}")
    _check_host(origin_host, host, (name,))


def _legacy_copy(row):
    return (row.get("reused") is True and "build_ns" in row and row["build_ns"] is None
            and _hex(row.get("reused_from"), (40, 64)))


def _fresh_build(row):
    return row.get("reused", False) is False and _positive(row.get("build_ns")) and "reused_from" not in row


def _reused_names(info, programs, *, legacy):
    reused = []
    for name in programs[1:]:
        row = info["binaries"][name]
        if "reference_build" in row:
            reference = row["reference_build"]
            if (not isinstance(reference, dict) or set(reference) != {"donor_sha256", "origin"}
                    or not _hex(reference["donor_sha256"]) or row.get("reused") is not True
                    or "build_ns" not in row or row["build_ns"] is not None):
                raise ValueError(f"invalid reference build receipt for {name}")
            if reference["origin"] is not None:
                _check_origin(reference["origin"], info.get("host"), name)
            elif not _legacy_copy(row):
                raise ValueError(f"missing reference origin for {name}")
            reused.append(name)
        elif not (_fresh_build(row) or (legacy and _legacy_copy(row))):
            raise ValueError(f"missing reference build receipt for {name}")
    if "build_references" in info:
        fresh = [name for name in programs[1:] if name not in reused]
        if legacy or not reused or not fresh or info["build_references"] != fresh:
            raise ValueError("reference selection disagrees with the build receipts")
    elif reused and tuple(reused) != programs[1:]:
        raise ValueError("incomplete reference build receipt")
    return reused


def _check_release(name, row, host, *, archived_go=False, require_go_pin=False):
    work = Path("$WORK")
    pinned = name == "go" and row.get("command") == portable_command(reference_command(name, work, go=GO_DRIVER), work)
    command = reference_command(name, work, go=GO_DRIVER if pinned else None)
    allowed = {portable_command(command, work)}
    if name == "rust":
        # The archived Cargo command used a separate target directory and repeated its lock requirement.
        command[command.index("--target-dir") + 1] = "$CARGO_TARGET_DIR"
        command.insert(-2, "--locked")
        allowed.add(portable_command(command, work))
    if (require_go_pin and not pinned) or not isinstance(row.get("command"), str) or row["command"] not in allowed:
        raise ValueError(f"invalid reference release command for {name}")
    _, expected = reference_environment(name, {}, go=GO_DRIVER if pinned else None)
    saved = {field: row[field] for field in BUILD_ENV if field in row}
    if name == "go" and not require_go_pin and saved != expected:
        # A copied build keeps its original receipt. Older drivers recorded no target overrides.
        for key in GO_TARGET_DEFAULTS:
            del expected["go_environment"][key]
    if saved != expected and not (archived_go and not pinned and not saved):
        raise ValueError(f"invalid reference release environment for {name}")
    if pinned:
        if "reference_build" in row:
            host = (row["reference_build"]["origin"] or {}).get("host")
        tools = host.get("tools") if isinstance(host, dict) else None
        versions = host.get("versions") if isinstance(host, dict) else None
        driver = tools.get("go") if isinstance(tools, dict) else None
        version = versions.get("go") if isinstance(versions, dict) else None
        if (not isinstance(driver, dict) or set(driver) != {"name", "sha256"}
                or driver["name"] != "go" or not _hex(driver["sha256"])
                or not isinstance(version, str) or not re.fullmatch(r"go version .+ [a-z0-9]+/[a-z0-9]+", version)):
            raise ValueError("invalid selected Go toolchain receipt")


def _source_paths(name, row, sources):
    paths = tuple(f"bench/apps/hash/{path}" for path in INPUTS[name])
    if any(not _hex(sources.get(path)) for path in paths):
        raise ValueError(f"missing reference source digest for {name}")
    if "source_sha256" in row and row["source_sha256"] != {Path(path).name: sources[path] for path in paths}:
        raise ValueError(f"reference source digests disagree for {name}")
    return paths


def _reference_rows(raw, names, sources, host):
    donor = parse_record(raw)
    programs = _programs(donor)
    known = programs[1:]
    if not names or len(set(names)) != len(names) or not set(names) <= set(known):
        raise ValueError("requested reference programs do not match the donor binary set")
    donor_sources = donor.get("sources")
    if not isinstance(donor_sources, dict):
        raise ValueError("missing reference sources")
    donor_host = donor.get("host")
    _check_host(donor_host, host, names)
    legacy = REUSE_SOURCE not in donor_sources
    _reused_names(donor, programs, legacy=legacy)
    rows = {}
    donor_sha = sha256(raw).hexdigest()
    for name in known:
        row = donor["binaries"][name]
        # A legacy Go row without recorded build settings can only stay outside the new comparison.
        _check_release(name, row, donor_host, archived_go=legacy and name == "go" and name not in names)
        paths = _source_paths(name, row, donor_sources)
        if name not in names:
            continue
        if any(sources.get(path) != donor_sources[path] for path in paths):
            raise ValueError(f"reference sources do not match for {name}")
        previous = row.get("reference_build")
        if previous is not None:
            origin = previous["origin"]
        elif _legacy_copy(row):
            origin = None
        else:
            if "base" not in donor:
                raise ValueError("reference donor has no base revision field")
            origin = {"prepared_sha256": donor_sha, "base": donor["base"], "host": donor_host,
                      "build_cpus": donor.get("build_cpus"), "build_ns": row["build_ns"]}
            _check_origin(origin, donor_host, name)
        reference = {"donor_sha256": donor_sha, "origin": origin}
        rows[name] = dict(row, build_ns=None, reused=True, reference_build=reference)
    return donor, rows


def binary_files(work, name, row):
    if name != "qq" and name not in INPUTS:
        raise ValueError(f"unknown reference program: {name}")
    paths = (_path(work, "bin", name), _path(work, "bin", "stripped", name))
    for path, key in zip(paths, ("", "stripped_")):
        size = row.get(f"{key}bytes")
        if (not _positive(size) or not path.is_file() or path.stat().st_size != size
                or digest(path) != row.get(f"{key}sha256")):
            raise ValueError(f"missing or changed reference executable {path}")
    return paths


def copy_references(donor, work, rows):
    for name, row in rows.items():
        for path, parts in zip(binary_files(donor, name, row), (("bin", name), ("bin", "stripped", name))):
            destination = _path(work, *parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with path.open("rb") as source, destination.open("xb") as output:
                shutil.copyfileobj(source, output)
            destination.chmod(0o755)
        binary_files(work, name, row)
        print(f"reused {name} reference", flush=True)


def verify_references(work, info, *, allow_legacy=False):
    programs = _programs(info)
    binaries = info["binaries"]
    legacy = allow_legacy and REUSE_SOURCE not in info["sources"]
    reused = _reused_names(info, programs, legacy=legacy)
    for name in programs[1:]:
        if name not in reused:
            if "source_sha256" in binaries[name]:
                _source_paths(name, binaries[name], info["sources"])
            _check_release(name, binaries[name], info["host"], archived_go=legacy and name == "go",
                           require_go_pin=name == "go" and not allow_legacy)
    path = _path(work, REFERENCE_MANIFEST)
    if not reused and not path.exists():
        return
    if not reused:
        raise ValueError("unexpected reference build receipt")
    _, expected = _reference_rows(_read_manifest(path), reused, info["sources"], info["host"])
    if any(binaries[name] != expected[name] for name in reused):
        raise ValueError("reference build receipt changed after prepare")


def read_references(donor, names, sources, host):
    raw = _read_manifest(_path(donor, "prepared.json"))
    info, rows = _reference_rows(raw, names, sources, host)
    verify_references(donor, info, allow_legacy=True)
    binaries = info["binaries"]
    files = {name: binary_files(donor, name, row) for name, row in binaries.items()}
    for name, row in binaries.items():
        if not valid_library_records(row.get("runtime_libraries")):
            raise ValueError(f"invalid recorded reference runtime libraries: {name}")
    for name, paths in files.items():
        if name != "qq" and any(runtime_libraries(path, cwd=donor) != binaries[name]["runtime_libraries"]
                                for path in paths):
            raise ValueError(f"reference runtime libraries changed: {name}")
    return raw, rows
