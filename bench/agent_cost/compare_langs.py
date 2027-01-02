#!/usr/bin/env python3
"""Reproducible multi-language benchmark for the default qq build and reference programs."""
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
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if __package__ == "bench.agent_cost":
    from ..measure import (GO_BUILD_OVERRIDES, GO_RUNTIME_UNSET, PYTHON_FLAGS, RUST_OPT, compiler_env,
                           go_build_env, go_runtime_env, round_orders)
    from ..verify_receipts import unique_fields
    from .compare_report import render_markdown
else:
    if not __package__:
        sys.path.insert(0, str(ROOT / "bench"))
    from measure import (GO_BUILD_OVERRIDES, GO_RUNTIME_UNSET, PYTHON_FLAGS, RUST_OPT, compiler_env,
                         go_build_env, go_runtime_env, round_orders)
    from verify_receipts import unique_fields
    from agent_cost.compare_report import render_markdown

TASKS_DIR = Path(__file__).resolve().parent / "tasks"

# Fixed arguments and exact stdout. Agreement alone cannot check a single installed language.
CASES = {
    "01_tot": ([], b"7275997960\n"),
    "02_fib_dp": ([], b"211325108\n"),
    "03_csv_sum": ([], b"144000240000\n"),
    "04_kv_json": ([], b"57600240000\n"),
    "05_crc32": ([], b"1331417882\n"),
    "06_cli_filter": (["WARN", "25000"], b"7502375000\n"),
    "07_ringbuf": ([], b"1376490270136280511\n"),
}

# Shared linker flags for the C and Rust reference programs.
REFERENCE_LIBS = {"05_crc32": ["-lz"]}

TOT_LANGS = [("qq", "qq"), ("py", "Python"), ("rs", "Rust"), ("go", "Go"), ("c", "C")]


def tot_source(source):
    """Read the top-level tot definition in the task's checked-in layout."""
    lines = iter(source.splitlines())
    for line in lines:
        prefix, paren, _ = line.partition("(")
        if not line[:1].isspace() and paren and prefix.split()[-1:] == ["tot"]:
            header = line.rstrip()
            braced = header.endswith("{")
            if not braced and not header.endswith(":"):
                break
            body = [line]
            for line in lines:
                if braced and line.rstrip() == "}":
                    return "\n".join([*body, line])
                if line and not line[0].isspace():
                    break
                body.append(line)
            if not braced:
                while len(body) > 1 and not body[-1].strip():
                    body.pop()
                if len(body) > 1:
                    return "\n".join(body)
            break
    raise ValueError("could not read the complete top-level tot definition from 01_tot")


def resolve_tiktoken():
    env_path = os.environ.get("QQ_TIKTOKEN_PATH")
    candidates = [Path(env_path)] if env_path else []
    candidates.append(ROOT / "node_modules" / "js-tiktoken")
    for cand in candidates:
        if cand and cand.is_dir():
            return str(cand.resolve())
    return None


def tokenize_batch(items):
    """Return {key: {o200k, cl100k}} using Node + js-tiktoken, or None if unavailable."""
    mod = resolve_tiktoken()
    if not mod or not shutil.which("node"):
        return None
    js = (
        "const fs = require('fs');"
        "const { getEncoding } = require(process.argv[1]);"
        "const o = getEncoding('o200k_base'), c = getEncoding('cl100k_base');"
        "const data = JSON.parse(fs.readFileSync(0, 'utf8'));"
        "const out = {};"
        "for (const [k, s] of Object.entries(data)) {"
        "  out[k] = { o200k: o.encode(s, [], []).length, cl100k: c.encode(s, [], []).length };"
        "}"
        "process.stdout.write(JSON.stringify(out));"
    )
    proc = subprocess.run(
        ["node", "-e", js, mod],
        input=json.dumps(items).encode("utf-8"),
        capture_output=True,
        check=True,
        timeout=60,
    )
    return json.loads(proc.stdout.decode("utf-8"))


def timed_runs(commands, order, warmup):
    # Compare raw bytes, including warmups. Text mode would normalise CRLF.
    samples = {key: [] for key in commands}
    outputs = {}
    child = go_runtime_env()
    for i, keys in enumerate(order):
        for key in keys:
            cmd = commands[key]
            start = time.perf_counter_ns()
            result = subprocess.run(cmd, env=child, capture_output=True, check=True, timeout=60)
            elapsed = time.perf_counter_ns() - start
            if i >= warmup:
                samples[key].append(elapsed)
            prior = outputs.setdefault(key, result.stdout)
            if result.stdout != prior:
                raise ValueError(f"stdout changed across runs of {cmd!r} from {prior!r} to {result.stdout!r}")
    return samples, outputs


def timed_builds(builds, order, env):
    samples = {key: [] for key in builds}
    earlier = []
    environments = {"qq": env, "go": go_build_env()}
    reference_env = compiler_env()
    for number, keys in enumerate(order, 1):
        for key in keys:
            cmd, output = builds[key]
            output.unlink(missing_ok=True)
            options = {"cwd": ROOT, "env": environments[key]} if key in environments else {"env": reference_env}
            start = time.perf_counter_ns()
            try:
                subprocess.run(cmd, capture_output=True, check=True, timeout=60, **options)
            except subprocess.CalledProcessError as error:
                if "-lz" in cmd:
                    detail = error.stderr.decode(errors="replace").strip()
                    msg = f"{cmd[0]} failed on 05_crc32. Check the zlib development files."
                    raise RuntimeError(f"{msg}\n{detail}") from error
                raise
            samples[key].append(time.perf_counter_ns() - start)
            if not output.is_file():
                raise ValueError(f"{cmd[0]} did not produce {output.name}")
            if number < len(order):
                saved = output.rename(output.with_suffix(f".{number}"))
                earlier.append((key, number, saved))
    return samples, earlier


def tool_version(cmd, lines=1, **options):
    if not shutil.which(cmd[0]) and not Path(cmd[0]).is_file():
        return None
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=10, **options)
    txt = (r.stdout or r.stderr).strip().splitlines()
    return " ".join(line.strip() for line in txt[:lines]) if txt else "unknown"


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def qq_build_receipt(cmd, out, env):
    measured = file_sha256(out)
    out.unlink()
    result = subprocess.run([*cmd, "--receipt", "-"], cwd=ROOT, env=env,
                            capture_output=True, text=True, check=True, timeout=60)
    try:
        receipt = json.loads(result.stdout, object_pairs_hook=unique_fields)
    except ValueError as err:
        raise ValueError(f"invalid qq build receipt for {out.name}") from err
    if (not isinstance(receipt, dict) or receipt.get("release") is not True
            or not isinstance(receipt.get("target"), str) or not receipt["target"]
            or receipt.get("artifact_sha256") != measured or file_sha256(out) != measured):
        raise ValueError(f"qq build receipt does not match the timed executable for {out.name}")
    return receipt


def run_output(exe, args):
    return subprocess.run([str(exe), *args], env=go_runtime_env(), capture_output=True, check=True, timeout=60).stdout


def check_answer(label, actual, expected):
    if actual != expected:
        raise ValueError(f"{label} printed {actual!r}, expected {expected!r}")


def stripped_size(strip_tool, exe, args, stdout):
    stripped = exe.with_name(f"stripped-{exe.name}")
    subprocess.run([strip_tool, "--strip-all", "-o", str(stripped), str(exe)],
                   check=True, timeout=60)
    actual = run_output(stripped, args)
    if actual != stdout:
        raise ValueError(f"stripping {exe.name} changed stdout from {stdout!r} to {actual!r}")
    return stripped.stat().st_size


def source_revision():
    try:
        rev = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return rev.stdout.strip()


def split_qq_tests(src):
    """Separate benchmark fixtures from their top-level indented tests without reformatting."""
    out, tests = [], []
    skipping = False
    for line in src.splitlines(keepends=True):
        if line.startswith(("test ", "test\t")):
            if not line.rstrip().endswith(":"):
                raise ValueError("benchmark fixtures require indented qq test blocks")
            skipping = True
        elif not line[0].isspace():
            skipping = False
        (tests if skipping else out).append(line)
    return "".join(out), "".join(tests)


def qq_sources(qq_bin, path, source, env):
    def headers(blocks):
        return [line.removeprefix("test").strip() for line in blocks.splitlines() if line.startswith("test")]

    code, tests = split_qq_tests(source)
    pretty = subprocess.run([str(qq_bin), "fmt", "--pretty", str(path)], cwd=ROOT, env=env,
                            capture_output=True, text=True, check=True, timeout=30).stdout
    formatted, formatted_tests = split_qq_tests(pretty)
    if not code.strip() or not formatted.strip() or headers(tests) != headers(formatted_tests):
        raise ValueError(f"qq fmt --pretty did not preserve the benchmark layout in {path}")
    return {"qq_code": code, "qq_tests": tests, "qq_pretty": formatted}


def cpu_model():
    try:
        with Path("/proc/cpuinfo").open(encoding="utf-8") as info:
            for line in info:
                key, _, value = line.partition(":")
                if key.strip() == "model name":
                    return value.strip()
    except OSError:
        pass
    return None


def check_qq_task(qq_bin, src_path, env):
    def report(command):
        result = subprocess.run([str(qq_bin), command, "--json", str(src_path)],
                                cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        if result.returncode:
            raise RuntimeError(f"qq {command} failed on {src_path}:\n{result.stdout}\n{result.stderr}")
        data = json.loads(result.stdout, object_pairs_hook=unique_fields)
        if not isinstance(data, dict):
            raise ValueError(f"invalid qq {command} report for {src_path}: {data!r}")
        return data

    diff = report("d")
    counts = diff.get("total"), diff.get("passed"), diff.get("failed"), diff.get("skipped", 0)
    if any(type(n) is not int for n in counts) or counts[0] <= 0 or counts != (counts[0], counts[0], 0, 0):
        raise ValueError(f"qq d did not pass all tests on {src_path}: {diff!r}")
    safe = report("safety")
    required_zero = ("root_unsafe_blocks", "root_uses_mem", "root_extern", "ownership_errors", "possible_leaks")
    counters = (*required_zero, "unsafe_blocks", "uses_mem", "proved")
    if (safe.get("ok") is not True or any(type(safe.get(k)) is not int or safe[k] < 0 for k in counters)
            or any(safe[k] for k in required_zero)):
        raise ValueError(f"{src_path} failed the benchmark safety checks with {safe!r}")
    return {k: safe[k] for k in ("ok", *counters)}


def default_rounds(count):
    # Use complete cycles of round_orders with at least nine measured rounds.
    return 12 if count in (3, 4) else 10


def run_suite(qq_bin, compile_runs, exec_runs, warmup, strip_tool=None):
    env = compiler_env(dict(os.environ, QQ_STD=str(ROOT / "std")))
    tasks = sorted(p.name for p in TASKS_DIR.iterdir() if p.is_dir() and (p / "prog.qq").is_file())
    if set(tasks) != CASES.keys():
        raise ValueError(f"task directories and expected results differ for {sorted(set(tasks) ^ CASES.keys())}")
    refs = [("c", "c", ("clang", "-O3")), ("rust", "rs", RUST_OPT)]
    refs = [ref for ref in refs if shutil.which(ref[2][0])]
    go = ("go", "build")
    has_go = bool(shutil.which(go[0]))
    python = ("python3", *PYTHON_FLAGS)
    has_py = bool(shutil.which(python[0]))
    compiled = 1 + len(refs) + has_go
    if compile_runs is None:
        compile_runs = default_rounds(compiled)
    if exec_runs is None:
        exec_runs = default_rounds(compiled + has_py)

    # Collect all sources for single-pass tokenization
    tok_inputs = {}
    programs = hashlib.sha256()
    lang_exts = [("qq", "prog.qq"), ("c", "prog.c"), ("rs", "prog.rs"), ("go", "prog.go"), ("py", "prog.py")]
    for t in tasks:
        for lang, fname in lang_exts:
            p = TASKS_DIR / t / fname
            if p.is_file():
                text = p.read_text(encoding="utf-8")
                programs.update(f"{t}/{fname}\0{text}\0".encode("utf-8"))
                tok_inputs[f"{t}:{lang}"] = text
                if lang == "qq":
                    for key, part in qq_sources(qq_bin, p, text, env).items():
                        tok_inputs[f"{t}:{key}"] = part

    snippets = [(label, tot_source(tok_inputs[f"01_tot:{lang}"])) for lang, label in TOT_LANGS]
    ilo_tot = (TASKS_DIR / "01_tot" / "ilo_calibration.txt").read_text(encoding="utf-8").strip()
    snippets.append(("ilo (README sample)", ilo_tot))
    cal_rows = []
    for label, snippet in snippets:
        key = f"cal:{label}"
        tok_inputs[key] = snippet
        cal_rows.append({"label": label, "source": snippet, "key": key})

    toks = tokenize_batch(tok_inputs)

    def counts(key):
        text = tok_inputs[key]
        tokens = toks[key] if toks else {"o200k": None, "cl100k": None}
        return dict(tokens, chars=len(text), loc=len(text.splitlines()))

    for row in cal_rows:
        row.update(counts(row.pop("key")))

    results = []
    receipt_builds = []
    strip_checks = []
    with tempfile.TemporaryDirectory(prefix="qq_cmp_") as tmp:
        tmp_dir = Path(tmp)
        for t in tasks:
            tdir = TASKS_DIR / t
            args, expected_out = CASES[t]
            safe = check_qq_task(qq_bin, tdir / "prog.qq", env)
            row = {
                "task": t,
                "args": args,
                "qq_safety": safe,
                "qq_code": counts(f"{t}:qq_code"),
                "qq_tests": counts(f"{t}:qq_tests"),
                "qq_pretty": counts(f"{t}:qq_pretty"),
                "langs": {},
            }
            out_qq = tmp_dir / f"{t}_qq"
            qq_cmd = [str(qq_bin), "build", "--release", str(tdir / "prog.qq"), "-o", str(out_qq)]
            builds = {"qq": (qq_cmd, out_qq)}
            row["langs"]["qq"] = counts(f"{t}:qq")
            flags = REFERENCE_LIBS.get(t, [])
            for key, ext, prefix in refs:
                output = tmp_dir / f"{t}_{ext}"
                cmd = [*prefix, str(tdir / f"prog.{ext}"), *flags, "-o", str(output)]
                builds[key] = (cmd, output)
                row["langs"][key] = dict(counts(f"{t}:{ext}"), link_flags=flags)
            if has_go:
                output = tmp_dir / f"{t}_go"
                builds["go"] = ([*go, "-o", str(output), str(tdir / "prog.go")], output)
                row["langs"]["go"] = counts(f"{t}:go")

            row["compile_order"] = list(round_orders(builds, compile_runs, 0))
            timings, earlier = timed_builds(builds, row["compile_order"], env)
            commands = {}
            for key, (_, exe) in builds.items():
                commands[key] = [str(exe), *args]
                row["langs"][key].update(compile_ns=timings[key], bin_bytes=exe.stat().st_size,
                                         compile_ms=round(statistics.median(timings[key]) / 1e6, 2))
            if has_py:
                commands["python"] = [*python, str(tdir / "prog.py"), *args]
                row["langs"]["python"] = dict(counts(f"{t}:py"), compile_ms=None, bin_bytes=None)

            order = list(round_orders(commands, exec_runs, warmup))
            row["run_order"] = order
            samples, outputs = timed_runs(commands, order, warmup)
            for key, lang in row["langs"].items():
                check_answer(f"{t} {key}", outputs[key], expected_out)
                lang["run_ns"] = samples[key]
                lang["run_ms"] = round(statistics.median(samples[key]) / 1e6, 2)
                if strip_tool and lang["bin_bytes"] is not None:
                    strip_checks.append((lang, Path(commands[key][0]), args, expected_out))

            # Check every earlier build without adding warmups or changing the compiler arguments.
            for key, number, exe in earlier:
                check_answer(f"{t} {key} build {number}", run_output(exe, args), expected_out)
                exe.unlink()

            row["stdout"] = expected_out.decode("utf-8").strip()
            results.append(row)
            receipt_builds.append((row, qq_cmd, out_qq))

        # Keep receipt builds and stripped-copy checks outside the measured runs.
        for row, cmd, out in receipt_builds:
            row["qq_build_receipt"] = qq_build_receipt(cmd, out, env)
        for lang, exe, args, stdout in strip_checks:
            lang["stripped_bin_bytes"] = stripped_size(strip_tool, exe, args, stdout)

    meta = {
        "platform": f"{platform.system()} {platform.machine()}",
        "cpu_model": cpu_model(),
        "cpu_affinity": sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
        "qq": tool_version([str(qq_bin), "--version"]),
        "suite_source_revision": source_revision(),
        "programs_sha256": programs.hexdigest(),
        "qq_sha256": file_sha256(qq_bin),
        "qq_build": "qq build --release",
        "reference_builds": {key: list(prefix) for key, _, prefix in refs},
        "clang": tool_version(["clang", "--version"], env=compiler_env()),
        "rustc": tool_version(["rustc", "--version"]),
        "go": tool_version(["go", "version"], cwd=ROOT, env=go_build_env()),
        "python3": tool_version([*python, "--version"]),
        "tokenizer": "js-tiktoken (o200k_base, cl100k_base)" if toks else "unavailable",
        "compile_runs": compile_runs,
        "exec_runs": exec_runs,
        "warmup": warmup,
    }
    if has_py:
        meta["python_flags"] = PYTHON_FLAGS
    if has_go:
        meta["reference_builds"]["go"] = list(go)
        meta.update(go_environment=GO_BUILD_OVERRIDES.copy(), go_runtime_unset=GO_RUNTIME_UNSET)
    if strip_tool:
        meta["strip_tool"] = tool_version([strip_tool, "--version"], lines=2) or Path(strip_tool).name
    return {"meta": meta, "tot_calibration": cal_rows, "tasks": results}


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 epilog="The C and Rust CRC-32 programs require the zlib development files (-lz).")
    ap.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    ap.add_argument("--compile-runs", type=int,
                    help="build rounds per task (default 12 for three or four compilers, 10 otherwise)")
    ap.add_argument("--runs", type=int,
                    help="execution rounds per task (default 12 for three or four programs, 10 otherwise)")
    ap.add_argument("--warmup", type=int, default=1, help="untimed execution rounds per task (default 1)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--markdown", action="store_true")
    ap.add_argument("--write-md", type=Path)
    ap.add_argument("--stripped-sizes", action="store_true",
                    help="verify and measure scratch copies made with llvm-strip --strip-all")
    args = ap.parse_args()
    if any(n is not None and n < 1 for n in (args.compile_runs, args.runs)) or args.warmup < 0:
        ap.error("compile and execution runs must be positive and warmup must be nonnegative")

    strip_tool = shutil.which("llvm-strip") if args.stripped_sizes else None
    if args.stripped_sizes and not strip_tool:
        ap.error("--stripped-sizes requires llvm-strip on PATH")
    report = run_suite(args.qq.resolve(), args.compile_runs, args.runs, args.warmup, strip_tool)
    markdown = render_markdown(report) if args.write_md or not args.json else None
    if args.write_md:
        args.write_md.write_text(markdown, encoding="utf-8")
    print(json.dumps(report, indent=2) if args.json else markdown)


if __name__ == "__main__":
    main()
