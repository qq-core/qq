"""Resolve numeric C11 symbols without changing a measured native executable."""
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
QQ = os.environ.get("QQ_BIN", str(ROOT / "bin/qq"))
# Debug output can start a local declaration on the opening line.
_HEADER = r'^static [^;(){}]*?\b(qqf_\d+)\([^;{}]*\)\s*\{'
DECL = re.compile(_HEADER + r'\s*$')
_DEBUG_DECL = re.compile(_HEADER)
_ENUM = re.compile(r'typedef (uint(?:8|16|32)_t) (qqet_\d+_\w+);')
_ENUM_NAME = re.compile(r'\bqqet_\d+_\w+\b')
STRING = r'"(?:[^"\\]|\\.)*"'
FRAME = re.compile(r'qq_frame qq_here(?: QQ_TEMP)?=\{qq_top,(' + STRING + '),(' + STRING + r'),(\d+)\};')
LINE = re.compile(r'^#line (\d+) (' + STRING + ')$')


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(data)
    return value.hexdigest()


def flags(target, debug=False):
    if target.endswith("-linux"):
        return ["-t", target, "--profile"]
    if target == "aarch64":
        return ["-t", target, "--profile", "-O3"]
    return ["-t", target, "--release", "-O3"] + (["-g"] if debug else [])


def build(qq, source, out, target, debug=False):
    compiler = Path(shutil.which(qq) or qq).resolve(strict=True)
    identity = digest(compiler)
    receipt = out.with_suffix(out.suffix + ".json")
    options = flags(target, debug)
    verify = ["--verify-output"] if target.endswith("-linux") or target == "aarch64" else []
    subprocess.run([compiler, "build", *options, *verify, "--receipt", receipt, "-o", out, source],
                   env=dict(os.environ, QQ_STD=os.getenv("QQ_STD", str(ROOT / "std"))), check=True)
    metadata = json.loads(receipt.read_text())
    if (metadata["target"] != target or metadata["release"] is not True
            or metadata["artifact_bytes"] != out.stat().st_size
            or metadata["artifact_sha256"] != digest(out)):
        raise ValueError(f"{target} receipt does not identify this artifact")
    if verify and metadata.get("backend_verified") is not True:
        raise ValueError(f"{target} profile build was not verified")
    if digest(compiler) != identity:
        raise ValueError("the compiler changed during the build")
    metadata.update(flags=options, compiler_sha256=identity)
    return metadata


def same_source(*receipts):
    if any(not isinstance(r["compiler"], str) or not r["compiler"] for r in receipts):
        raise ValueError("missing compiler identity")
    keys = {(r["source_sha256"], r["compiler"], r["compiler_sha256"]) for r in receipts}
    if len(keys) != 1:
        raise ValueError("the compiler or sources changed during capture, rebuild the profile")


COUNTERS = ("calls", "alloc_calls", "realloc_calls", "requested_bytes")
DIRECT_ALLOCATIONS = "direct.allocations"
UNITS = {"macos.sample": "thread_samples", "linux.perf": "cpu_samples",
         "linux.sigprof": "cpu_samples", DIRECT_ALLOCATIONS: "requested_bytes"}
_VERIFIER_TOTALS = ("verified_functions", "verified_instructions")
_VERIFIER_COUNTS = (*_VERIFIER_TOTALS, "verified_branches", "verified_syscalls", "verified_indirect_calls")
_RECEIPT_COUNTS = ("bounds_proved", "bounds_retained", "reachable_trust_count", "reachable_extern_count",
                   *_VERIFIER_COUNTS)


def validate_receipt(row, target, options, *, legacy=False):
    for field in ("artifact_sha256", "compiler_sha256", "source_sha256"):
        value = row[field]
        if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
            raise ValueError(f"invalid {field} in capture")
    if row["target"] != target or row["flags"] != options:
        raise ValueError("unexpected build target or flags")
    if not legacy and (type(row["schema"]) is not int or row["schema"] != 1 or row["release"] is not True):
        raise ValueError("unexpected build schema or release mode")
    if not legacy or "artifact_bytes" in row:
        size = row["artifact_bytes"]
        if type(size) is not int or not 0 < size < 2**64:
            raise ValueError("invalid artifact_bytes in capture")
    verified = row.get("backend_verified")
    if "backend_verified" in row and type(verified) is not bool:
        raise ValueError("invalid backend_verified in capture")
    for field in _RECEIPT_COUNTS:
        if field in row:
            count = row[field]
            if type(count) is not int or not 0 <= count < 2**64:
                raise ValueError(f"invalid {field} in capture")
            if verified is False and field in _VERIFIER_COUNTS and count:
                raise ValueError(f"nonzero {field} in unverified capture")
            if verified is True and field in _VERIFIER_TOTALS and not count:
                raise ValueError(f"zero {field} in verified capture")


def validate_run(profile):
    if not isinstance(profile["warnings"], list) or any(not isinstance(w, str) for w in profile["warnings"]):
        raise ValueError("invalid capture warnings")
    if "machine" in profile and (not isinstance(profile["machine"], str) or not profile["machine"]):
        raise ValueError("invalid capture machine")
    run = profile["run"]
    fields = ("elapsed_ns", "user_ns", "system_ns", "max_rss_bytes", "stdout_bytes")
    if (any(type(run[k]) is not int or not 0 <= run[k] < 2**64 for k in fields)
            or run["user_ns"] + run["system_ns"] >= 2**64
            or not re.fullmatch("[0-9a-f]{64}", run["stdout_sha256"])):
        raise ValueError("invalid child measurements or output digest")


def validate(profile):
    """Check capture-time identities without opening paths from a saved report."""
    validate_run(profile)
    primary = profile["build"]
    if "allocations" in profile:
        counters = profile["allocations"]
        if any(type(counters[k]) is not int or not 0 <= counters[k] <= 2**64-1 for k in COUNTERS):
            raise ValueError("invalid diagnostic counters")
    method = profile["method"]
    direct = method == DIRECT_ALLOCATIONS
    if not direct and "records" in profile or method not in UNITS or profile["unit"] != UNITS[method]:
        raise ValueError("inconsistent capture method or unit")
    if method in ("macos.sample", "linux.perf") or "requested_seconds" in profile:
        seconds = profile["requested_seconds"]
        if type(seconds) is not int or not 0 < seconds < 2**64:
            raise ValueError("invalid requested duration")
    if method != "macos.sample":
        if profile["machine"] not in ("x86_64", "aarch64") or profile["map_builds"] != []:
            raise ValueError("unexpected direct capture identity")
        expected = [(primary, profile["machine"] + "-linux", False)]
    else:
        if (type(profile["sample_uuid_verified"]) is not bool or
                not re.fullmatch(r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}", profile["image_uuid"])):
            raise ValueError("missing image identity")
        if primary["target"] == "aarch64":
            if (profile["machine"] != "arm64" or profile["map_builds"] != []
                    or primary.get("backend_verified") is not True):
                raise ValueError("unexpected direct macOS capture identity")
            expected = [(primary, "aarch64", False)]
        else:
            debug, plain = profile["map_builds"]
            expected = [(debug, "c11", True), (plain, "c11", False), (primary, "native", False)]
    same_source(primary, *profile["map_builds"])
    for r, target, debug in expected:
        validate_receipt(r, target, flags(target, debug) + (["--allocations"] if direct else []))


def c_string(literal):
    # The emitter uses octal UTF-8 bytes and escapes question marks.
    if "\\" not in literal:
        return literal[1:-1]
    return ast.literal_eval("b" + literal.replace(r"\?", "?")).decode()


def signature(line):
    return line.rstrip().replace("static inline ", "static ", 1)


class _Symbols(Mapping):
    """Keep compact rows and make a frame dictionary only when a symbol is used."""

    def __init__(self, rows, cwd):
        self.rows = rows
        self.relative = {}
        if not cwd or cwd == "/":
            return
        prefix = cwd.rstrip("/") + "/"
        labels = {path for _, path, _ in rows.values() if path}
        for path in labels:
            if not path.startswith(prefix):
                continue
            relative = path[len(prefix):]
            # Reserve SDK labels and keep distinct inputs from sharing a label.
            if relative.startswith("std/") or relative in labels:
                continue
            if all(part not in ("", ".", "..") for part in relative.split("/")):
                self.relative[path] = relative

    def __len__(self):
        return len(self.rows)

    def __iter__(self):
        return iter(self.rows)

    def __getitem__(self, key):
        name, path, line = self.rows[key]
        return dict(name=name, file=self.relative.get(path, path), line=line)


def symbols(debug, optimized, *, cwd=None):
    """Match declared identities with one streaming pass over each C file."""
    decls = {}
    for line in optimized:
        if match := DECL.match(line):
            if match[1] in decls:
                raise ValueError(f"duplicate declaration {match[1]}")
            decls[match[1]] = signature(line)
    result = {}
    aliases = {}
    paths = {}
    current = ref = None
    for line in debug:
        line = line.rstrip("\r\n")
        # The debug emitter gives enums a name and declares the underlying
        # integer in its portable typedef. Compare the exact storage type.
        if line.startswith("typedef ") and (alias := _ENUM.fullmatch(line)):
            if alias[2] in aliases:
                raise ValueError(f"duplicate enum declaration {alias[2]}")
            aliases[alias[2]] = alias[1]
        elif match := _DEBUG_DECL.match(line):
            current = match[1]
            header = signature(match[0])
            if "qqet_" in header:
                header = _ENUM_NAME.sub(lambda m: aliases.get(m[0], m[0]), header)
            if decls.pop(current, None) != header:
                raise ValueError(f"unmatched release and debug declarations for {current}")
            if ref and ref[2] not in paths:
                paths[ref[2]] = c_string(ref[2])
            result[current] = (current, paths[ref[2]], int(ref[1])) if ref else (current, None, 0)
        elif current and (frame := FRAME.match(line)):
            _, path, number = result[current]
            if (number != int(frame[3]) or
                    (path and c_string(frame[2]) not in (path, Path(path).name))):
                raise ValueError(f"source and frame locations disagree for {current}")
            result[current] = c_string(frame[1]), path, number
            current = None
        elif line == "}":
            current = None
        ref = LINE.fullmatch(line)
    if not result or decls:
        raise ValueError("unmatched release and debug declarations")
    return _Symbols(result, cwd)


def map_build(qq, source, dest):
    cwd = Path.cwd()
    # The compiler preserves a symlinked root in absolute inputs (e.g. /var on macOS).
    path = Path(source)
    if path.is_absolute() and cwd not in path.parents and cwd != cwd.parent and ".." not in path.parts:
        # Keep project-internal links in the relative label, even when
        # a nested link reaches the working directory a second time.
        try:
            for parent in reversed(path.parents):
                if parent.samefile(cwd):
                    cwd = parent
                    break
        except OSError:
            pass  # Leave source diagnostics to the compiler.
    debug, plain = dest / "frames.c", dest / "plain.c"
    first = build(qq, source, debug, "c11", True)
    second = build(qq, source, plain, "c11")
    same_source(first, second)
    with debug.open(encoding="utf-8") as lines, plain.open(encoding="utf-8") as optimized:
        return (first, second), symbols(lines, optimized, cwd=str(cwd))
