"""Resolve numeric C11 symbols without changing a measured native executable."""
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
QQ = os.environ.get("QQ_BIN", str(ROOT / "bin/qq"))
DECL = re.compile(r'^static [^;(){}]*?\b(qqf_\d+)\([^;{}]*\)\s*\{\s*$')
STRING = r'"(?:[^"\\]|\\.)*"'
FRAME = re.compile(r'qq_frame qq_here=\{qq_top,(' + STRING + '),(' + STRING + r'),(\d+)\};')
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
    return ["-t", target, "--release", "-O3"] + (["-g"] if debug else [])


def build(qq, source, out, target, debug=False):
    compiler = Path(shutil.which(qq) or qq).resolve(strict=True)
    identity = digest(compiler)
    receipt = out.with_suffix(out.suffix + ".json")
    options = flags(target, debug)
    subprocess.run([compiler, "build", *options, "--receipt", receipt, "-o", out, source],
                   env=dict(os.environ, QQ_STD=os.getenv("QQ_STD", str(ROOT / "std"))), check=True)
    metadata = json.loads(receipt.read_text())
    if (metadata["target"] != target or metadata["release"] is not True
            or metadata["artifact_bytes"] != out.stat().st_size
            or metadata["artifact_sha256"] != digest(out)):
        raise ValueError(f"{target} receipt does not identify this artifact")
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
        debug, plain = profile["map_builds"]
        expected = [(debug, "c11", True), (plain, "c11", False), (primary, "native", False)]
    same_source(primary, *profile["map_builds"])
    for r, target, debug in expected:
        for field in ("artifact_sha256", "compiler_sha256", "source_sha256"):
            if not re.fullmatch("[0-9a-f]{64}", r[field]):
                raise ValueError(f"invalid {field} in capture")
        if (type(r["schema"]) is not int or r["schema"] != 1 or r["target"] != target or r["release"] is not True
                or type(r["artifact_bytes"]) is not int or r["artifact_bytes"] <= 0
                or r["flags"] != flags(target, debug) + (["--allocations"] if direct else [])):
            raise ValueError("unexpected build target or flags")


def c_string(literal):
    # The emitter uses octal UTF-8 bytes and escapes question marks.
    if "\\" not in literal:
        return literal[1:-1]
    return ast.literal_eval("b" + literal.replace(r"\?", "?")).decode()


def signature(line):
    return line.rstrip().replace("static inline ", "static ", 1)


def symbols(debug, optimized):
    """Match declared identities with one streaming pass over each C file."""
    decls = {}
    for line in optimized:
        if match := DECL.match(line):
            if match[1] in decls:
                raise ValueError(f"duplicate declaration {match[1]}")
            decls[match[1]] = signature(line)
    result = {}
    current = ref = None
    for line in debug:
        line = line.rstrip("\r\n")
        if match := DECL.match(line):
            current = match[1]
            if decls.pop(current, None) != signature(line):
                raise ValueError(f"unmatched release and debug declarations for {current}")
            result[current] = dict(name=current, file=c_string(ref[2]) if ref else None,
                                   line=int(ref[1]) if ref else 0)
        elif current and (frame := FRAME.match(line)):
            info = result[current]
            path = info["file"]
            if (info["line"] != int(frame[3]) or
                    (path and c_string(frame[2]) not in (path, Path(path).name))):
                raise ValueError(f"source and frame locations disagree for {current}")
            info["name"] = c_string(frame[1])
            current = None
        elif line == "}":
            current = None
        ref = LINE.fullmatch(line)
    if not result or decls:
        raise ValueError("unmatched release and debug declarations")
    return result


def map_build(qq, source, dest):
    debug, plain = dest / "frames.c", dest / "plain.c"
    first = build(qq, source, debug, "c11", True)
    second = build(qq, source, plain, "c11")
    same_source(first, second)
    with debug.open(encoding="utf-8") as lines, plain.open(encoding="utf-8") as optimized:
        return (first, second), symbols(lines, optimized)
