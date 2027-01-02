"""Time whole command-line programs. Validate every byte before accepting a sample."""
import argparse
import hashlib
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from agent_cost.compare_langs import qq_sources, tokenize_batch
from direct_host import unique_fields
from measure import GO_RUNTIME_UNSET, ROOT, RUN_A64, go_build_env, go_runtime_env, require_tools, round_orders, run
from apps import fixtures
from apps.release import GO_BUILD_OVERRIDES, check_release_receipt

TASKS = {"reports": fixtures.reports, "stacks": fixtures.stacks,
         "terrain": fixtures.terrain, "links": fixtures.links}
LANGS = {"qq": "qq", "Rust": "rs", "Go": "go", "Python": "py"}
RSS_METHOD = "GNU time %M in KiB, one separate verified process per program after timing"
# Ignore user site packages and Python startup settings such as allocation tracing.
PYTHON_FLAGS = ("-I",)


def build(src, tmp, qq, env, *, go_env=None, build_argv=None):
    # Receipt writes require a path without symlink components.
    tmp = Path(tmp).resolve()
    qq_exe, rust_exe, go_exe = (tmp / name for name in ("qq", "rust", "go"))
    if go_env is None:
        go_env = go_build_env()
    builds = {
        "qq": [qq, "build", "--release", "--receipt", tmp / "qq.json", src["qq"], "-o", qq_exe],
        # Keep the checkout location out of source paths embedded in release binaries.
        "Rust": ["rustc", "--edition=2024", "-C", "opt-level=3", f"--remap-path-prefix={ROOT}=.",
                 src["Rust"], "-o", rust_exe],
        "Go": ["go", "build", "-trimpath", "-o", go_exe, src["Go"]],
    }
    child_envs = {"qq": env, "Go": go_env}
    for lang, argv in builds.items():
        run(argv, env=child_envs.get(lang))
    if build_argv is not None:
        build_argv.update({lang: list(map(os.fspath, argv)) for lang, argv in builds.items()})
    return {"qq": [qq_exe], "Rust": [rust_exe], "Go": [go_exe],
            "Python": [sys.executable, *PYTHON_FLAGS, src["Python"]]}


def parse_links(data, lang):
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=unique_fields)
    except ValueError as exc:
        raise RuntimeError(f"Invalid links JSON from {lang} ({exc})") from exc


def measure(commands, path, expected, orders):
    child = go_runtime_env()
    samples = {lang: [] for lang in commands}
    outputs = dict.fromkeys(commands, expected)
    for i, order in enumerate(orders):
        for lang in order:
            cmd = [*commands[lang], path]
            start = time.perf_counter_ns()
            result = subprocess.run(cmd, check=False, capture_output=True, cwd=ROOT, timeout=60, env=child)
            ns = time.perf_counter_ns() - start
            if i == 0 and path.name == "links" and not result.returncode:
                # Object key order and escape spellings vary. Freeze each verified serialization.
                if parse_links(result.stdout, lang) != parse_links(expected, "fixture"):
                    raise RuntimeError(f"Wrong links or form fields from {lang}")
                outputs[lang] = result.stdout
            if result.returncode or result.stdout != outputs[lang]:
                detail = result.stderr.decode(errors="replace").strip()
                raise RuntimeError(f"{path.name} / {lang} failed on run {i}. Exit {result.returncode}, "
                                   f"got {len(result.stdout)} bytes, expected {len(outputs[lang])}. {detail}")
            if i:
                samples[lang].append(ns)
    return samples, outputs


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(exe):
    body = Path(exe).read_bytes()
    return {"exe_sha256": sha(body), "exe_bytes": len(body)}


def release_receipt(commands, binaries, version, *, target=None):
    executable = commands["qq"][0]
    receipt = json.loads(executable.with_suffix(".json").read_bytes(), object_pairs_hook=unique_fields)
    check_release_receipt(receipt, executable)
    if target is not None and receipt["target"] != target:
        raise ValueError(f"receipt target {receipt['target']!r} does not match {target!r}")
    binary = binaries["qq"]
    if ("qq " + receipt["compiler"] != version or receipt["artifact_sha256"] != binary["exe_sha256"]
            or receipt["artifact_bytes"] != binary["exe_bytes"]):
        raise RuntimeError("Inconsistent qq build receipt")
    return receipt


def source_digest(target, commands, binaries, version):
    return release_receipt(commands, binaries, version, target=target)["source_sha256"]


def check_app(qq, path, env):
    data = json.loads(run([qq, "safety", "--json", path], env=env).stdout, object_pairs_hook=unique_fields)
    if not isinstance(data, dict):
        raise ValueError(f"Invalid benchmark safety report: {path}")
    # Older qq reports have only a whole-graph extern count. Zero is sufficient.
    keys = ("root_unsafe_blocks", "root_uses_mem", "root_extern" if "root_extern" in data else "extern",
            "ownership_errors", "possible_leaks")
    if data.get("ok") is not True or any(type(data.get(k)) is not int or data[k] != 0 for k in keys):
        raise ValueError(f"Unverified benchmark application: {path}")
    return {k: data[k] for k in keys}


def source_paths(names):
    sources = {}
    for name in names:
        folder = (HERE.parent if name == "links" else HERE) / name
        sources[name] = {lang: folder / f"{name}.{ext}" for lang, ext in LANGS.items()}
    return sources


def source_metrics(paths, qq, env):
    text = {p.name: p.read_bytes().decode("utf-8") for files in paths.values() for p in files.values()}
    items = text.copy()
    for files in paths.values():
        src = files["qq"]
        parts = qq_sources(qq, src, text[src.name], env)
        items[src.name + ".prod"] = parts["qq_code"]
        items[src.name + ".tests"] = parts["qq_tests"]
        items[src.name + ".pretty"] = parts["qq_pretty"]
    tokens = tokenize_batch(items)
    rows = {}
    for name, src in text.items():
        rows[name] = {"lines": len(src.splitlines()), "sha256": sha(src.encode()),
                      "o200k": tokens[name]["o200k"] if tokens else None}
        if tokens:
            if name.endswith(".qq"):
                rows[name].update(prod_o200k=tokens[name + ".prod"]["o200k"],
                                  test_o200k=tokens[name + ".tests"]["o200k"],
                                  qq_pretty_prod_o200k=tokens[name + ".pretty"]["o200k"])
            else:
                # Only links.qq has in-file tests in this suite.
                rows[name].update(prod_o200k=tokens[name]["o200k"], test_o200k=0)
    return rows


def peak_kib(command, path, expected):
    # The small launcher keeps the Python parent's resident heap out of the child peak.
    result = path.with_name("peak.txt")
    result.unlink(missing_ok=True)
    proc = subprocess.run(["time", "-o", result, "-f", "%M", "--", *command, path], cwd=ROOT,
                          stdout=subprocess.PIPE, timeout=60, check=True, env=go_runtime_env())
    if proc.stdout != expected:
        raise RuntimeError(f"RSS run produced different output for {path.name}")
    peak = int(result.read_text().strip())
    if peak <= 0:
        raise RuntimeError("GNU time did not report a resident set size")
    return peak


def benchmark(names, runs=12, rss=False):
    qq = os.environ.get("QQ_BIN", str(Path(ROOT) / "bin/qq"))
    require_tools(qq, "rustc", "go")
    qq = Path(shutil.which(qq)).absolute()
    compiler_hash = sha(qq.read_bytes())
    # The downloadable benchmark archive uses the caller’s SDK.
    std = Path(ROOT) / "std"
    env = dict(os.environ, QQ_STD=str(std)) if std.is_dir() else None
    go_env = go_build_env()
    versions = {"qq": run([qq, "--version"], env=env).stdout.strip(),
                "Rust": run(["rustc", "-V"]).stdout.split(" (")[0],
                "Go": run(["go", "version"], env=go_env).stdout.split()[2],
                "Python": platform.python_version()}
    system = "macOS" if sys.platform == "darwin" else platform.system()
    cpu = platform.processor() or platform.machine()
    if RUN_A64:
        cpu = run(["sysctl", "-n", "machdep.cpu.brand_string"]).stdout.strip()
    elif Path("/proc/cpuinfo").is_file():
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "model name":
                cpu = value.strip()
                break
    orders = list(round_orders(LANGS, runs, warmup=1))
    report = {"platform": system + " " + platform.machine(), "versions": versions,
              "compiler_sha256": compiler_hash, "cpu": cpu,
              "os_version": platform.mac_ver()[0] if RUN_A64 else platform.release(),
              "date": datetime.now(timezone.utc).date().isoformat(), "runs": runs, "warmup": 1,
              "order_including_warmup": orders, "go_environment": GO_BUILD_OVERRIDES.copy(),
              "go_runtime_unset": GO_RUNTIME_UNSET, "python_flags": PYTHON_FLAGS,
              "build_argv": {}, "tasks": {}}
    if hasattr(os, "sched_getaffinity"):
        report["cpu_affinity"] = sorted(os.sched_getaffinity(0))
    if rss:
        require_tools("time")
        if sys.platform != "linux" or "gnu time" not in run(["time", "--version"]).stdout.lower():
            raise SystemExit("--rss requires GNU time on Linux")
        report["peak_rss"] = RSS_METHOD
    sources = source_paths(names)
    metrics = source_metrics(sources, qq, env)
    for name, paths in sources.items():
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            safety = check_app(qq, paths["qq"], env)
            build_argv = report["build_argv"][name] = {}
            commands = build(paths, tmp, qq, env, go_env=go_env, build_argv=build_argv)
            binaries = {lang: digest(cmd[0]) for lang, cmd in commands.items()}
            receipt = release_receipt(commands, binaries, versions["qq"], target=report.get("target"))
            if "target" not in report:
                report.update(target=receipt["target"], backend_verified=receipt["backend_verified"])
                if receipt["target"] == "native":
                    versions["Clang"] = run(["clang", "--version"]).stdout.splitlines()[0]
            path = tmp / name
            expected = TASKS[name](path)
            input_hash = sha(path.read_bytes())
            samples, outputs = measure(commands, path, expected, orders)
            rows = {}
            for lang in commands:
                p = paths[lang]
                row = rows[lang] = dict(metrics[p.name], **binaries[lang], ns=samples[lang])
                if rss:
                    row["peak_kib"] = peak_kib(commands[lang], path, outputs[lang])
                if sha(p.read_bytes()) != row["sha256"] or digest(commands[lang][0]) != binaries[lang]:
                    raise RuntimeError(f"Source or executable changed during measurement: {p}")
                if name == "links":
                    row.update(output_bytes=len(outputs[lang]), output_sha256=sha(outputs[lang]))
            if sha(path.read_bytes()) != input_hash:
                raise RuntimeError(f"Input changed during measurement: {name}")
            report["tasks"][name] = {"input_bytes": path.stat().st_size, "input_sha256": input_hash,
                                     "output_bytes": len(expected), "output_sha256": sha(expected),
                                     "qq_safety": safety, "qq_source_sha256": receipt["source_sha256"],
                                     "programs": rows}
    if sha(qq.read_bytes()) != compiler_hash:
        raise RuntimeError("Compiler changed during measurement")
    return report


def main():
    block_rounds = 12
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=block_rounds,
                        help=f"measured runs after one warmup (default {block_rounds})")
    parser.add_argument("--comparison", action="store_true", help="require complete interleaved comparison blocks")
    parser.add_argument("--only", choices=TASKS)
    parser.add_argument("--json", action="store_true", help="include raw nanoseconds and checksums")
    parser.add_argument("--rss", action="store_true", help="also measure peak KiB with GNU time on Linux")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    complete = args.runs % block_rounds == 0
    if args.comparison and not complete:
        parser.error(f"--comparison requires complete {block_rounds}-round blocks")
    data = benchmark([args.only] if args.only else TASKS, args.runs, args.rss)
    data["comparison_schedule"] = dict(complete=complete, block_rounds=block_rounds)
    if args.json:
        print(json.dumps(data, indent=2))
        return
    print(data["platform"], data["target"], data["versions"])
    if not complete:
        unit = "round" if args.runs == 1 else "rounds"
        print(f"Verified {args.runs} {unit} per workload. Comparison requires complete {block_rounds}-round blocks.")
        return
    print(f"Median of {args.runs} runs after one warmup. Startup, input and output included.")
    print("Both token counts use o200k_base. File counts include tests. Production counts exclude tests and use "
          "qq fmt --pretty for qq and the checked-in formatting for other languages.")
    columns = "{:<10} {:>10} {:>10} {:>11} {:>17}" + (" {:>11}" if args.rss else "")
    for task, info in data["tasks"].items():
        print(f"\n{task} · {info['input_bytes']:,} bytes in · {info['output_bytes']:,} reference bytes verified")
        print(columns.format("Program", "Median ms", "File lines", "File tokens", "Production tokens", "Peak KiB"))
        for lang, row in info["programs"].items():
            ms = statistics.median(row["ns"]) / 1e6
            key = "qq_pretty_prod_o200k" if lang == "qq" else "prod_o200k"
            tokens = row["o200k"]
            raw, production = ("—", "—") if tokens is None else (tokens, row[key])
            peak = row["peak_kib"] if args.rss else ""
            print(columns.format(lang, f"{ms:.2f}", row["lines"], raw, production, peak))


if __name__ == "__main__":
    main()
