"""Profile one optimized QQ program or inspect a saved capture without running it again."""
import argparse
import json
import math
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__:
    from . import build, compare, events, report, sampling
else:
    import build
    import compare
    import events
    import report
    import sampling

DIAGNOSTIC_METHODS = (*events.ALLOCATION_METHODS, "c11.events")


def profile(args, dest):
    if getattr(args, "allocations", False) or getattr(args, "live", False) or getattr(args, "events", False):
        return events.capture(args, dest)
    binary = dest / "qq-profiled"
    if sys.platform == "linux":
        if __package__:
            from . import linux
        else:
            import linux
        if platform.machine() not in linux.ARCH:
            raise ValueError("direct Linux capture requires x86_64 or aarch64")
        receipt = build.build(args.qq, args.program, binary, platform.machine() + "-linux")
        result = linux.capture(binary, args.argv, args.seconds, args.interval_ms)
        artifacts = []
        attribution = "ELF DWARF"
        warnings = result.pop("warnings")
    elif sys.platform == "darwin":
        receipt = build.build(args.qq, args.program, binary, "aarch64" if args.direct else "native")
        if args.direct:
            artifacts, mapping = [], {}
        else:
            artifacts, mapping = build.map_build(args.qq, args.program, dest)
            build.same_source(receipt, *artifacts)
        result = sampling.capture(binary, args.argv, args.seconds, args.interval_ms, mapping, direct=args.direct)
        attribution = "Mach-O function symbol" if args.direct else "C11 declaration"
        warnings = ["Thread samples include waits. Inlined calls may appear in their caller."]
        if args.direct:
            warnings.append("Direct profiling changes code generation and has no QQ source-line mapping.")
        if not result["sample_uuid_verified"]:
            warnings.append("Sampler omitted image UUIDs. Checked child PID, name and binary digest.")
    else:
        raise ValueError("capture on Linux or macOS, or load a capture with --report")
    if build.digest(binary) != receipt["artifact_sha256"]:
        raise ValueError("the measured binary changed during capture")
    if result["samples"] < 100:
        warnings.append("Few samples. Repeat with a longer workload before ranking small differences.")
    if result["run"]["elapsed_ns"] > args.seconds * 1_000_000_000:
        warnings.append("The sampled interval may cover only part of the run.")
    unknown = [key for key, frame in result["frames"].items()
               if key.startswith("qqf_") and not frame.get("file")]
    if unknown:
        warnings.append(f"{len(unknown)} unresolved QQ symbols retained without source attribution.")
    return dict(schema=report.SCHEMA, build=receipt, machine=platform.machine(),
                attribution=attribution, map_builds=artifacts, warnings=warnings,
                sample_resolution_pct=100/result["samples"], **result)


def save(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, sort_keys=True, separators=(",", ":"), allow_nan=False)
        f.write("\n")


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate JSON field in profile")
    return result


def _finite(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite number in profile")
    return value


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique,
                      parse_float=_finite, parse_constant=_finite)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--qq", default=build.QQ)
    parser.add_argument("--seconds", default=10, type=int, help="maximum sampling duration")
    parser.add_argument("--interval-ms", default=1, type=int)
    parser.add_argument("--direct", action="store_true", help="sample direct ARM64 on Apple Silicon macOS")
    diagnostic = parser.add_mutually_exclusive_group()
    diagnostic.add_argument("--live", action="store_true", help="track current and peak requested heap bytes in generated C")
    diagnostic.add_argument("--allocations", action="store_true",
                            help="count calls and requested bytes in a separate C11 build")
    diagnostic.add_argument("--events", action="store_true",
                            help="time calls and allocations in a separate C11 build")
    parser.add_argument("--instrument", default="", help="match functions to instrument in a diagnostic build")
    parser.add_argument("--top", default=5, type=int)
    parser.add_argument("--focus", default="", help="name, symbol or source substring")
    parser.add_argument("--callers-in", default="", help="nearest ancestor matching a name, symbol or source substring")
    parser.add_argument("--json", action="store_true", help="print the compact ranked report as JSON")
    parser.add_argument("--save", type=Path, help="write the full capture to a new file")
    parser.add_argument("--require-sample-uuid", action="store_true",
                        help="require macOS sample to confirm the executable UUID in every capture")
    parser.add_argument("--report", type=Path, help="read a full capture without executing a program")
    parser.add_argument("--compare", nargs=2, type=Path, metavar=("BEFORE", "AFTER"), help="compare two full captures")
    parser.add_argument("--folded", type=Path, help="export matching stacks to a new file")
    parser.add_argument("program", type=Path, nargs="?")
    parser.add_argument("argv", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if sum(x is not None for x in (args.program, args.report, args.compare)) != 1:
        parser.error("supply a QQ program, --report FILE or --compare BEFORE AFTER")
    if args.save and not args.program or args.folded and args.compare:
        parser.error("--save requires a program and --folded requires a program or --report")
    if (args.allocations or args.live or args.events) and (not args.program or args.folded):
        mode = "--live" if args.live else "--events" if args.events else "--allocations"
        parser.error(mode + " requires a program and cannot export sampled stacks")
    if args.instrument and not (args.allocations or args.live or args.events):
        parser.error("--instrument requires --events, --allocations or --live")
    if args.direct and (sys.platform != "darwin" or platform.machine() != "arm64" or not args.program
                        or args.allocations or args.live or args.events):
        parser.error("--direct requires Apple Silicon macOS program sampling")
    if args.callers_in and (not args.focus or args.compare or args.allocations or args.live or args.events):
        parser.error("--callers-in requires --focus with sampled stacks from one capture")
    if min(args.seconds, args.interval_ms, args.top) < 1:
        parser.error("duration, interval and top must be positive")
    outputs = [p for p in (args.save, args.folded) if p]
    if any(p.exists() or not p.parent.is_dir() for p in outputs) or len({p.resolve() for p in outputs}) < len(outputs):
        parser.error("outputs require distinct new paths in existing directories")
    if args.require_sample_uuid and args.program and (
            sys.platform != "darwin" or args.allocations or args.live or args.events):
        parser.error("--require-sample-uuid requires macOS process sampling")

    def check_uuid(data, side):
        if not args.require_sample_uuid:
            return
        if data["method"] != "macos.sample":
            raise ValueError("--require-sample-uuid requires macos.sample captures")
        if data["sample_uuid_verified"] is not True:
            if args.json:
                error = dict(error="missing_sample_uuid", input=side)
                parser.exit(1, json.dumps(error, separators=(",", ":")) + "\n")
            raise ValueError(f"{side} lacks a sampler-verified executable UUID")

    try:
        if args.compare:
            before, after = map(_load, args.compare)
            result = compare.compare(before, after, args.top, args.focus)
            check_uuid(before, "before")
            check_uuid(after, "after")
            if result["method"] == "macos.sample":
                result["sample_uuid_verified"] = dict(before=before["sample_uuid_verified"],
                                                      after=after["sample_uuid_verified"])
        else:
            if args.report:
                data = _load(args.report)
                if not report.symbol_only(data):
                    data["warnings"].append("Locations refer to source at build time. Current files may differ.")
            else:
                with tempfile.TemporaryDirectory(prefix="qq-profile-") as root:
                    data = profile(args, Path(root))
            if data["method"] in DIAGNOSTIC_METHODS:
                check_uuid(data, "report")
                if args.folded:
                    raise ValueError("--folded requires sampled stacks")
                if args.callers_in:
                    raise ValueError("--callers-in requires sampled stacks")
                events.validate(data)
                result = events.rank(data, args.top, args.focus)
            else:
                build.validate(data)
                check_uuid(data, "report" if args.report else "capture")
                result = report.rank(data, args.top, args.focus, args.folded, callers_in=args.callers_in)
            if args.save:
                save(args.save, data)
        if args.json:
            print(json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False))
        elif args.compare:
            compare.display(result)
        elif result["method"] in DIAGNOSTIC_METHODS:
            events.display(result)
        else:
            report.display(result)
    except (OSError, KeyError, IndexError, OverflowError, RecursionError,
            TypeError, AttributeError, ValueError, subprocess.CalledProcessError) as err:
        if args.json:
            code = "output_mismatch" if isinstance(err, compare.OutputMismatch) else "profile_failed"
            parser.exit(1, json.dumps(dict(error=code, message=str(err)), separators=(",", ":")) + "\n")
        parser.exit(1, f"qq profile failed, {err}\n")


if __name__ == "__main__":
    main()
