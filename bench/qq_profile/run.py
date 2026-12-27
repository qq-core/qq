"""Profile one optimized QQ program or inspect a saved capture without running it again."""
import argparse
import json
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__:
    from . import build, report, sampling
else:
    import build
    import report
    import sampling


def profile(args, dest):
    if sys.platform != "darwin":
        raise ValueError("use macOS for sample capture, or load a capture with --report")
    binary = dest / "qq-profiled"
    receipt = build.build(args.qq, args.program, binary, "native")
    artifacts, mapping = build.map_build(args.qq, args.program, dest)
    build.same_source(receipt, *artifacts)
    result = sampling.capture(binary, args.argv, args.seconds, args.interval_ms, mapping)
    if build.digest(binary) != receipt["artifact_sha256"]:
        raise ValueError("the measured binary changed during capture")
    warnings = ["Thread samples include waits. Inlined calls may appear in their caller."]
    if not result["sample_uuid_verified"]:
        warnings.append("Sampler omitted image UUIDs. Checked child PID, name and binary digest.")
    if result["samples"] < 100:
        warnings.append("Few samples. Repeat with a longer workload before ranking small differences.")
    if result["run"]["elapsed_ns"] > args.seconds * 1_000_000_000:
        warnings.append("The sampled interval may cover only part of the run.")
    unknown = [key for key, frame in result["frames"].items()
               if key.startswith("qqf_") and not frame.get("file")]
    if unknown:
        warnings.append(f"{len(unknown)} unresolved QQ symbols retained without source attribution.")
    return dict(schema=report.SCHEMA, build=receipt, machine=platform.machine(),
                attribution="C11 declaration", map_builds=artifacts, warnings=warnings,
                sample_resolution_pct=100/result["samples"], **result)


def save(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, sort_keys=True, separators=(",", ":"))
        f.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", default=build.QQ)
    parser.add_argument("--seconds", default=10, type=int, help="maximum sampling duration")
    parser.add_argument("--interval-ms", default=1, type=int)
    parser.add_argument("--top", default=5, type=int)
    parser.add_argument("--focus", default="", help="name, symbol or source substring")
    parser.add_argument("--json", action="store_true", help="print the compact ranked report as JSON")
    parser.add_argument("--save", type=Path, help="write the full capture to a new file")
    parser.add_argument("--report", type=Path, help="read a full capture without executing a program")
    parser.add_argument("--folded", type=Path, help="export matching stacks to a new file")
    parser.add_argument("program", type=Path, nargs="?")
    parser.add_argument("argv", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if bool(args.program) == bool(args.report) or args.report and args.save:
        parser.error("supply a QQ program with arguments or --report FILE")
    if min(args.seconds, args.interval_ms, args.top) < 1:
        parser.error("duration, interval and top must be positive")
    outputs = [p for p in (args.save, args.folded) if p]
    if any(p.exists() or not p.parent.is_dir() for p in outputs) or len({p.resolve() for p in outputs}) < len(outputs):
        parser.error("outputs require distinct new paths in existing directories")
    try:
        if args.report:
            data = json.loads(args.report.read_text(encoding="utf-8"))
            data["warnings"].append("Locations refer to source at build time. Current files may differ.")
        else:
            with tempfile.TemporaryDirectory(prefix="qq-profile-") as root:
                data = profile(args, Path(root))
        build.validate(data)
        result = report.rank(data, args.top, args.focus, args.folded)
        if args.save:
            save(args.save, data)
        if args.json:
            print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        else:
            report.display(result)
    except (OSError, KeyError, TypeError, AttributeError, ValueError, subprocess.CalledProcessError) as err:
        parser.exit(1, f"qq profile failed, {err}\n")


if __name__ == "__main__":
    main()
