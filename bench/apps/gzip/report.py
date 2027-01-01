"""Check saved gzip results and recompute their summaries."""

import argparse
import json
import re
import sys
from pathlib import Path, PurePosixPath

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from apps.flagship import (SAFETY_CHECKS, check_safety_counts, identity_json, parse_build_json, rss_page_size,
                           valid_rss)
from apps.gzip import isolation
from apps.gzip.commands import (INLINE_CODECS, LEVELS, NATIVE_DECODERS, NATIVE_PROGRAMS, check_executables,
                                check_gzip_version, gnu_args, inline_stage, native_args, python_codec)
from apps.gzip.measurements import (MIN_COMPARISON_ROUNDS, OUTPUT_MODE, OUTPUT_UMASK, WILLIAMS, balance_block,
                                    check_corpus, check_storage, comparison_ready, compression_size_comparison,
                                    paired_times, schedule, schedule_kind, summary_rows)
from apps.release import RELEASE_TARGETS
from apps.runtime import validate_runtime
from verify_receipts import COUNTERS, KEYS, NUMBERS


def require(condition, message):
    if not condition:
        raise ValueError(message)


def positive(n):
    # File sizes and clock readings come from signed 64-bit types.
    return type(n) is int and 0 < n < (1 << 63)


def is_sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def valid_argv(argv):
    return (isinstance(argv, list) and bool(argv)
            and all(isinstance(arg, str) and arg and "\0" not in arg for arg in argv)
            and argv[0].rpartition("/")[2] not in ("", ".", ".."))


def canonical_path(value):
    if not isinstance(value, str) or "\0" in value:
        return None
    path = PurePosixPath(value)
    if path.anchor == "/" and path.name and ".." not in path.parts and str(path) == value:
        return path
    return None


def check_release(report):
    qq, hashes = report["qq"], report["sha256"]
    argv, receipt = qq["argv"], qq["receipt"]
    require(valid_argv(argv) and len(argv) == 8 and argv[1:4] == ["build", "--release", "--receipt"]
            and argv[5] == "-o",
            "expected qq build --release")
    built, source = map(canonical_path, argv[6:])
    require(source is not None and source.parts[-4:] == ("bench", "apps", "gzip", "main.qq"),
            "invalid qq release source path")
    require(built is not None and argv[4] == str(built.with_suffix(".json")),
            "invalid qq release receipt path")
    # The executable is temporary. Replay the receipt fields that can be checked without the file.
    require(isinstance(receipt, dict) and receipt.keys() == KEYS
            and all(type(receipt[key]) is int and 0 <= receipt[key] < 1 << 64 for key in NUMBERS)
            and receipt["schema"] == 1 and isinstance(receipt["compiler"], str) and receipt["compiler"]
            and receipt["target"] in RELEASE_TARGETS and receipt["release"] is True
            and receipt["backend_verified"] is False and not any(receipt[key] for key in COUNTERS)
            and positive(receipt["artifact_bytes"]) and receipt["reachable_extern_count"] == 0
            and is_sha256(qq["compiler_sha256"]) and is_sha256(receipt["source_sha256"])
            and is_sha256(receipt["artifact_sha256"]) and receipt["artifact_sha256"] == hashes["qq"],
            "release receipt mismatch")
    safety = qq["safety"]
    if isinstance(safety, dict) and safety.keys() == set(SAFETY_CHECKS):
        # Early reports only saved the six zero counts.
        require(all(type(value) is int and value == 0 for value in safety.values()), "qq safety check failed")
    else:
        check_safety_counts(safety, source, receipt)


def check_commands(report):
    if report["schema"] >= 3 or "tools" in report:
        require(isinstance(report.get("tools"), dict), "invalid gzip tool versions")
        check_gzip_version(report["tools"].get("gzip"))
    programs, hashes = report["programs"], report["sha256"]
    # Only reports predating the command digest could time a copy of the release.
    if report["schema"] >= 3 or "commands" in hashes:
        require(is_sha256(hashes.get("commands")), "invalid recorded gzip command identity")
        require(programs["qq"]["argv"][0] == report["qq"]["argv"][6], "timed qq executable differs from release output")
    decode, level = report["operation"] == "decompress", report["level"]
    require((decode and level is None) or (type(level) is int and level in LEVELS), "invalid gzip level")
    original, source = report["input"]["path"], report["timed_input"]["path"]
    require(canonical_path(original) and canonical_path(source), "invalid input path")
    require(not decode or original != source, "archive reuses original input path")
    limit = report["input"]["bytes"] if decode else None
    external_python = "zlib-ng-cli" in hashes
    require(not external_python or (not decode and "python-zlib-ng" in programs
                                    and is_sha256(hashes["zlib-ng-cli"])), "invalid zlib-ng command identity")
    atomic_inline = report.get("atomic_inline", False)
    native = "zlib-ng-native" in programs
    # The runner always measures one of these codec groups alongside any selected references.
    python_codecs = programs.keys() & {f"python-{codec}" for codec in INLINE_CODECS}
    if native:
        valid_cohort = not (external_python or python_codecs)
    elif external_python:
        valid_cohort = python_codecs == {"python-zlib-ng"}
    else:
        valid_cohort = "python-zlib" in python_codecs
    require(valid_cohort, "invalid gzip codec cohort")
    if "atomic_inline" in report:
        require(atomic_inline is True and report["schema"] >= 2 and not (native or external_python),
                "invalid inline publication settings")
    # Direct output predates both sibling CPU checks and schema 3 input readings.
    legacy = report["schema"] < 3 and isolation.VERDICT not in report
    require("gzip" in programs and report["runner_fsync"] is False
            and report["atomic_gnu"] is (atomic_inline or native or external_python)
            and (report["atomic_gnu"] or legacy),
            "gzip publication settings mismatch")
    # Inline codecs share one interpreter. Each other program needs its own executable path.
    interpreters = {(programs[name]["argv"][0], hashes[name]) for name in python_codecs}
    require(len(interpreters) <= 1, "inconsistent gzip Python interpreter")
    # Compare redundant separators and dots without resolving symlinks or PATH entries containing "..".
    executables = {str(PurePosixPath(job["argv"][0])).replace("//", "/") for job in programs.values()}
    require(len(executables) == len(programs.keys() - python_codecs) + len(interpreters), "reused executable path")
    # The runner removes old outputs before launch. Neither an output nor its stage may replace a command.
    outputs = {original, source, *executables}
    output_dirs = set()
    if external_python:
        cli = programs["python-zlib-ng"]["argv"]
        require(len(cli) == 6 and canonical_path(cli[2]), "benchmark command mismatch for python-zlib-ng")
        outputs.add(cli[2])

    # Both zlib bindings use the same decoder in each generation of the runner.
    decoders = ("bounded", "members") if atomic_inline else ("members", "single")
    for name, job in programs.items():
        output, argv = job.get("output"), job["argv"][1:]
        path = canonical_path(output)
        require(path, f"invalid output path for {name}")
        output_dirs.add(path.parent)
        require(output not in outputs, f"reused output path for {name}")
        outputs.add(output)
        require(job["stdout"] is (name == "gzip"), f"output mode mismatch for {name}")
        expected = None
        if name == "gzip":
            expected = gnu_args(source, level, decode=decode)
        elif name in NATIVE_PROGRAMS and (not decode or name in NATIVE_DECODERS):
            expected = native_args(source, output, level, decoded_size=limit)
        elif name == "python-zlib-ng" and external_python:
            expected = ["-BI", argv[1], *native_args(source, output, level)]
        elif name.startswith("python-") and (codec := name.removeprefix("python-")) in INLINE_CODECS:
            target = str(inline_stage(Path(output))) if atomic_inline else output
            if atomic_inline:
                require(target not in outputs, f"reused staging path for {name}")
                outputs.add(target)
            if decode and codec != "cramjam":
                for key in decoders:
                    expected = ["-B", "-c", python_codec(codec, level, True, decoder=key), source, target]
                    if argv == expected:
                        decoders = (key,)
                        break
            else:
                expected = ["-B", "-c", python_codec(codec, level, decode), source, target]
        require(argv == expected, f"benchmark command mismatch for {name}")
    # Timings include publication and the runner records one output mount.
    require(len(output_dirs) == 1, "gzip output paths must share a directory")
    if decode:
        # Only the archive made in the fresh output directory has a known encoder level.
        directory, = output_dirs
        generated = directory / "reference.gz" == PurePosixPath(source)
        require(generated == (level is not None), "gzip archive level does not match its source")
        timed = report["timed_input"]
        if report["schema"] >= 4 or "encoder_argv" in timed or "members" in timed:
            expected = [programs["gzip"]["argv"][0], *gnu_args(original, level)] if generated else None
            require("encoder_argv" in timed and timed["encoder_argv"] == expected, "gzip archive encoder mismatch")
            require(positive(timed.get("members")) and (not generated or timed["members"] == 1),
                    "invalid gzip archive member count")


def check_archive(encoded, decoded, members=1):
    # After the minimum gzip header and trailer, each Deflate length and distance
    # pair needs at least two bits and can emit at most 258 bytes (RFC 1951).
    require(encoded >= 20 * members and decoded <= (encoded - 18 * members) * 4 * 258,
            "gzip archive too small for the recorded corpus")


def replay(report, *, require_isolation=False):
    schema = report["schema"]
    require(type(schema) is int and schema in (1, 2, 3, 4), "unknown report schema")
    operation = report["operation"]
    require(operation in ("compress", "decompress"), "unknown operation")
    source, timed = report["input"], report["timed_input"]
    for item in (source, timed):
        require(positive(item["bytes"]) and is_sha256(item["sha256"]), "invalid input identity")
    check_corpus(report.get("profile"), source["bytes"])
    if operation == "compress":
        require(timed == source and "encoder_argv" not in timed and "members" not in timed,
                "compression input mismatch")
    if "storage" in report:
        check_storage(report["storage"], same_input=operation == "compress",
                      generated_input=report["profile"] != "file",
                      generated_archive=operation == "decompress" and report["level"] is not None)

    programs, hashes = report["programs"], report["sha256"]
    require(isinstance(programs, dict) and isinstance(hashes, dict) and len(programs) >= 2 and "qq" in programs,
            "invalid program set or digests")
    for name, job in programs.items():
        require(isinstance(job, dict) and valid_argv(job.get("argv")) and type(job.get("stdout")) is bool
                and is_sha256(hashes.get(name)),
                f"invalid program record for {name}")
    check_release(report)
    check_commands(report)
    if operation == "decompress":
        check_archive(timed["bytes"], source["bytes"], timed.get("members", 1))
    check_executables(programs, hashes)
    if schema >= 3 or "runtime" in hashes or "runtime" in report:
        modules = {name for name in hashes if name.startswith("module-")}
        require(is_sha256(hashes.get("runtime")) and all(is_sha256(hashes[name]) for name in modules),
                "invalid runtime source or codec digest")
        validate_runtime(report.get("runtime"), programs.keys() | modules)
    # Schema 3 is recorded only on Linux, where every output has a checked mode.
    posix_modes = schema >= 3 or "output_umask" in report
    require(not posix_modes or report.get("output_umask") == f"{OUTPUT_UMASK:04o}", "invalid output umask")
    count = len(programs)
    rounds = report["rounds"]
    kind = WILLIAMS if schema == 1 else schedule_kind(count)
    if schema >= 2:
        require(report.get("schedule") == kind and is_sha256(hashes.get("measure")), "invalid schedule identity")
    block = balance_block(count, kind)
    require(bool(rounds) and type(report["block_size"]) is int and report["block_size"] == block
            and report["balanced"] is (len(rounds) % block == 0), "invalid round count or balance")

    # The first recorded round determines the base order even if JSON keys are sorted.
    first = [s["program"] for s in rounds[0]]
    require(len(first) == count and set(first) == set(programs), "first round program mismatch")
    _, first_positions = schedule(tuple(range(count)), 1, kind)
    names = tuple(name for _, name in sorted(zip(first_positions, first)))
    page_size = rss_page_size(report.get("host", {}))
    sizes = {}
    for number, (row, expected) in enumerate(zip([report["warmup"], *rounds], schedule(names, len(rounds), kind))):
        label = f"round {number}" if number else "warmup"
        require(tuple(s["program"] for s in row) == expected, f"{label} order mismatch")
        for sample in row:
            name = sample["program"]
            size, digest = sample["output_bytes"], sample["output_sha256"]
            require(positive(size) and is_sha256(digest) and sizes.setdefault(name, size) == size,
                    f"{label} {name} output identity mismatch")
            require(sample.get("output_mode") == f"{OUTPUT_MODE:04o}" if posix_modes else "output_mode" not in sample,
                    f"{label} {name} output mode mismatch")
            if operation == "decompress":
                require(size == source["bytes"] and digest == source["sha256"], f"{label} {name} output mismatch")
            elif not number:
                check_archive(size, source["bytes"])
            if number:
                require(positive(sample["wall_ns"]) and "vmhwm_kib" not in sample,
                        f"{label} {name} invalid timing sample")
            else:
                peak = sample["vmhwm_kib"]
                require("wall_ns" not in sample and valid_rss(peak, page_size, limit=1 << 63),
                        f"{label} {name} invalid VmHWM")

    ready = comparison_ready(len(rounds), block)
    verdict = isolation.assess(report, report.get("host"))
    if verdict is None:
        require(isolation.VERDICT not in report, "unexpected gzip isolation verdict")
    else:
        require(schema >= 2 and identity_json(report.get(isolation.VERDICT)) == identity_json(verdict)
                and all(is_sha256(hashes.get(name)) for name in isolation.SOURCE_FILES),
                "gzip isolation verdict or source identity differs")
    reads, issue = isolation.diagnostic(report, schema, verdict, required=require_isolation)
    if require_isolation and issue:
        raise ValueError(issue)
    # Earlier standalone reports can contain verified medians for an incomplete block.
    saved = report["summary"]
    if reads:
        present = False
    elif verdict is None:
        present = ready or (saved is not None and len(rounds) >= MIN_COMPARISON_ROUNDS)
    else:
        # Validate older summaries with missing memory readings before withholding them.
        present = ready and isolation.qualified(verdict) and (not issue or saved is not None)
    summary = summary_rows(report, names, source["bytes"]) if present else None
    require(identity_json(summary) == identity_json(saved), "summary differs from saved samples")
    result = dict(operation=operation, rounds=len(rounds), balanced=report["balanced"],
                  summary=summary if ready and not issue else None)
    if issue:
        result["diagnostic"] = issue
    if verdict is not None:
        result[isolation.VERDICT] = verdict
    if result["summary"] is not None:
        result["median_qq_over_reference_time"] = paired_times(rounds)
        if operation == "compress":
            result["size_comparison"] = compression_size_comparison(summary)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     epilog="Replay uses the saved JSON. Artifact digests are recorded values.")
    parser.add_argument("report", type=Path)
    parser.add_argument("--require-isolation", action="store_true", help="require VmHWM and sibling CPU checks")
    args = parser.parse_args()
    try:
        result = replay(parse_build_json(args.report.read_bytes()), require_isolation=args.require_isolation)
    except (IndexError, KeyError, OSError, TypeError, ValueError) as exc:
        parser.exit(1, f"gzip report failed ({exc})\n")
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
