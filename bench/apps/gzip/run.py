#!/usr/bin/env python3
"""Generate a mixed-entropy corpus and compare gzip compression or decompression."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import random
import shutil
import subprocess
import sys
import tempfile
import zlib
from datetime import datetime, timezone

RUNNER = pathlib.Path(__file__).resolve()
ROOT = RUNNER.parents[3]
APP = RUNNER.with_name("main.qq")

sys.path.insert(0, str(ROOT / "bench"))
from apps.flagship import (SAFETY_CHECKS, check_qq, check_safety_counts, digest, mount_identity, parse_build_json,
                           source_revision)
from apps.gzip import isolation
from apps.gzip.commands import (LEVELS, REFERENCE_ENCODERS, check_executables, gnu_args, inline_stage,
                                native_args, probe_gzip, python_codec)
from apps.gzip.measurements import (CHUNK, MIB, MIN_COMPARISON_ROUNDS, MIN_CORPUS_MIB, OUTPUT_MODE, PROFILES,
                                    ROUND_TRANSITIONS, MeasurementPaused, check_corpus, check_storage,
                                    balance_block, checkpoint, compare, comparison_ready, print_summary,
                                    schedule_kind, summary_rows, verify, write_report)
from apps.release import check_release_receipt
from apps.rg.isolation import COUNTER_NOTE
from apps.runtime import capture_runtime


def make_ndjson(path: pathlib.Path, minimum: int) -> None:
    """Emit deterministic, variable records. Keep the last row complete."""
    rng = random.Random(0x71716A736F6E)
    routes = ["/v2/jobs", "/v1/docs", "/v1/search", "/v1/sessions", "/v2/metrics",
              "/v2/events", "/v1/rates", "/v3/comments", "/v1/users", "/v1/cards"]
    statuses = [200] * 10 + [201, 204, 302, 400, 404, 408, 429, 500, 503]
    regions = ["us-east", "us-west", "eu-central", "au-south", "ap-northeast"]
    verbs = ["GET", "GET", "GET", "POST", "PATCH", "DELETE"]
    size = rows = 0
    with path.open("wb") as out:
        while size < minimum:
            timestamp = 1704067200000 + rows * 5 + rng.randrange(5)
            region = rng.choice(regions)
            method = rng.choice(verbs)
            route = rng.choice(routes)
            item = rng.randrange(1, 100000)
            status = rng.choice(statuses)
            elapsed = rng.randrange(5, 1800)
            sent = rng.randrange(1, 32768)
            request = rng.getrandbits(64)
            cached = "true" if method == "GET" and rng.getrandbits(1) else "false"
            row = (f'{{"ts_ms":{timestamp},"region":"{region}","method":"{method}","path":"{route}/{item}",'
                   f'"status":{status},"latency_ms":{elapsed},"bytes":{sent},'
                   f'"id":"{request:016x}","cached":{cached}}}\n')
            size += out.write(row.encode("ascii"))
            rows += 1


def make_corpus(path: pathlib.Path, size_mib: int, profile: str = "mixed") -> None:
    if size_mib < MIN_CORPUS_MIB:
        raise ValueError(f"corpus must be at least {MIN_CORPUS_MIB} MiB")
    if profile == "ndjson":
        make_ndjson(path, size_mib * MIB)
        return
    if profile not in ("mixed", "history"):
        raise ValueError("unknown corpus profile")
    rng = random.Random(0x71712D677A6970 + (profile == "history"))
    total = size_mib * MIB
    section = total // 4
    tail = total - section * 4
    if profile == "history":
        with path.open("wb") as out:
            json_line = (b'{"time":"2026-12-24T12:34:56Z","level":"info","method":"POST",'
                         b'"path":"/v1/items","status":200,"bytes":65535}\n')
            for _ in range(section // len(json_line)):
                out.write(json_line)
            while out.tell() < section:
                out.write(json_line[: section - out.tell()])
            base = rng.randbytes(8192)
            left = section
            phase = 0
            while left:
                rotated = base[phase:] + base[:phase]
                block = rotated * 2
                n = min(2 * len(base), left)
                out.write(block[:n])
                left -= n
                phase = (phase + 19) & (len(base) - 1)
            left = section
            while left:
                n = min(CHUNK, left)
                raw = bytearray(rng.randbytes(n))
                for i, value in enumerate(raw):
                    if value < 205:
                        raw[i] = 65
                out.write(raw)
                left -= n
            left = section + tail
            while left:
                n = min(CHUNK, left)
                out.write(rng.randbytes(n))
                left -= n
        return
    log_line = b"2026-12-24T12:34:56Z INFO worker=qq-gzip route=/compress bytes=65535 status=200\n"
    with path.open("wb") as out:
        for _ in range(section // len(log_line)):
            out.write(log_line)
        while out.tell() < section:
            out.write(log_line[: section - out.tell()])
        left = section
        while left:
            n = min(CHUNK, left)
            out.write(rng.randbytes(n))
            left -= n
        skew_remaining = section
        while skew_remaining:
            n = min(CHUNK, skew_remaining)
            raw = bytearray(rng.randbytes(n))
            for i, value in enumerate(raw):
                if value < 205:
                    raw[i] = 65
            out.write(raw)
            skew_remaining -= n
        mixed_remaining = section + tail
        line = b"route=/api/v1/items status=200 bytes=1024\n"
        motif = (line * (CHUNK // len(line) + 1))[:CHUNK]
        while mixed_remaining:
            n = min(CHUNK, mixed_remaining)
            if (mixed_remaining // CHUNK) & 1:
                out.write(motif[:n])
            else:
                out.write(rng.randbytes(n))
            mixed_remaining -= n


def build_qq(qq, binary, child_env):
    compiler_sha = digest(qq)
    safety = check_qq(qq, APP, env=child_env)
    checks = (*SAFETY_CHECKS, "reachable_trust_count", "reachable_extern_count", "extern", "ok")
    print(" ".join(f"{k}={safety[k]}" for k in checks))
    receipt = binary.with_suffix(".json")
    argv = [qq, "build", "--release", "--receipt", receipt, "-o", binary, APP]
    build = subprocess.run(argv, env=child_env, capture_output=True, text=True)
    if build.returncode:
        raise RuntimeError(f"qq build failed: {build.stderr or build.stdout}")
    proof = parse_build_json(receipt.read_bytes())
    check_release_receipt(proof, binary)
    if proof["reachable_extern_count"] != 0:
        raise ValueError("Expected a qq release receipt without reachable externs")
    check_safety_counts(safety, APP, proof)
    if compiler_sha != digest(qq):
        raise RuntimeError("qq compiler changed during the release build")
    print(f"qq={qq} compiler={proof['compiler']} target={proof['target']} release=yes compiler_sha256={compiler_sha} "
          f"source_sha256={proof['source_sha256']} artifact_sha256={proof['artifact_sha256']}")
    return dict(argv=list(map(str, argv)), compiler_sha256=compiler_sha, receipt=proof,
                safety={key: safety[key] for key in checks})


def python_probes(args):
    probes = {"zlib": "import zlib as native\nprint(native.ZLIB_RUNTIME_VERSION)"}
    if args.zlib_ng:
        probes["zlib-ng"] = ("from zlib_ng import __version__, zlib_ng as native\n"
                             "print(__version__, native.ZLIBNG_VERSION)")
    if args.cramjam:
        probes["cramjam"] = ("import cramjam\nfrom cramjam import cramjam as native\n"
                             "print(cramjam.__version__, cramjam.backend)")
    return probes


def python_jobs(args, source, temp, jobs, modules, child_env):
    # Resolve extensions exactly as the timed programs do, including their working directory.
    versions = {}
    for codec, probe in python_probes(args).items():
        python = [sys.executable, "-B", "-c"]
        probe += "\nprint(getattr(native, '__file__', 'builtin'))"
        result = subprocess.run([*python, probe], cwd=temp, env=child_env, text=True, capture_output=True, timeout=30)
        if result.returncode:
            raise RuntimeError(f"cannot load python-{codec}: {result.stderr}")
        version, module = result.stdout.splitlines()
        print(f"python-{codec} version={version} module={module}")
        if module != "builtin":
            modules[codec] = pathlib.Path(module)
        output = temp / f"{codec}.out"
        script = python_codec(codec, args.level, args.decode)
        jobs[f"python-{codec}"] = ([*python, script, source, inline_stage(output)], output, False)
        versions[f"python-{codec}"] = version
    return versions


def zlib_ng_cli_job(cli, level, source, temp, jobs, modules, child_env):
    command = [pathlib.Path(sys.executable).resolve(), "-BI", cli]
    identity = json.loads(subprocess.check_output([*command, "--identity"], cwd=temp, env=child_env, timeout=30))
    modules["zlib-ng"] = pathlib.Path(identity["extension"]).resolve(strict=True)
    print("python-zlib-ng", json.dumps(identity, sort_keys=True))
    output = temp / "zlib-ng.out"
    jobs["python-zlib-ng"] = ([*command, *native_args(source, output, level)], output, False)
    return identity


def measurement_storage(corpus, source, output):
    storage = {}
    for name, path in (("input", corpus), ("timed_input", source), ("output", output)):
        mount = None
        if sys.platform == "linux":
            try:
                mount = mount_identity(path)
            except (OSError, ValueError):
                pass
        storage[name] = mount
    check_storage(storage, same_input=corpus == source, generated_input=corpus == output / "mixed.bin",
                  generated_archive=source == output / "reference.gz")
    return storage


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--size-mib", type=int, default=MIN_CORPUS_MIB)
    ap.add_argument("--profile", choices=PROFILES, default="mixed",
                    help="ndjson rounds the requested size up to a complete record")
    ap.add_argument("--input", type=pathlib.Path, help=f"use an existing file of at least {MIN_CORPUS_MIB} MiB")
    ap.add_argument("--runs", type=int, help="default to full balanced blocks covering at least nine rounds")
    ap.add_argument("--comparison", action="store_true", help="require at least nine rounds and no partial blocks")
    ap.add_argument("--require-isolation", action="store_true",
                    help="require Linux single-CPU affinity, isolated VmHWM and sibling CPU checks")
    ap.add_argument("--level", type=int, choices=LEVELS, default=6)
    ap.add_argument("--qq-bin", default=str(ROOT / "bin" / "qq"))
    decode_reference = "flate2-rust"
    references = REFERENCE_ENCODERS
    for flag, label in references.items():
        interface = f"{label} gzip encoder accepting INPUT OUTPUT LEVEL"
        if flag == decode_reference:
            interface += " or decoder accepting -d INPUT OUTPUT MAX_BYTES"
        ap.add_argument(f"--{flag}-bin", help=interface)
    ap.add_argument("--decode", action="store_true", help="decompress one shared gzip stream to regular files")
    ap.add_argument("--decode-archive", type=pathlib.Path,
                    help="with --decode, reuse a gzip file that expands to the original input")
    ap.add_argument("--zlib-ng-native-bin", type=pathlib.Path,
                    help="replace Python codecs with native zlib-ng. Accepts INPUT OUTPUT LEVEL for compression, "
                         "-d INPUT OUTPUT MAX_BYTES for extraction and --version")
    ap.add_argument("--zlib-ng", action="store_true", help="also measure the Python zlib-ng binding")
    ap.add_argument("--zlib-ng-cli", type=pathlib.Path,
                    help="replace Python codecs with a zlib-ng encoder script for compression. "
                         "Accepts INPUT OUTPUT LEVEL, publishes atomically and reports JSON with --identity")
    ap.add_argument("--cramjam", action="store_true", help="also measure the Python cramjam gzip binding")
    ap.add_argument("--json", type=pathlib.Path, help="write a new JSON report with every verified sample")
    ap.add_argument("--pause-file", type=pathlib.Path, help="yield before preparation and between verified samples")
    ap.add_argument("--keep", action="store_true", help="keep generated corpus and outputs")
    args = ap.parse_args()
    if args.json is not None and os.path.lexists(args.json):
        ap.error(f"report already exists at {args.json}")
    reference_bins = {key: value for key in references
                      if (value := getattr(args, key.replace("-", "_") + "_bin"))}
    if args.decode and (args.zlib_ng_cli or reference_bins.keys() - {decode_reference}):
        ap.error("external encoder commands only support compression")
    if not args.decode and args.decode_archive:
        ap.error("--decode-archive requires --decode")
    if args.decode_archive and not args.decode_archive.is_file():
        ap.error("--decode-archive must be a file")
    native = args.zlib_ng_native_bin.resolve() if args.zlib_ng_native_bin else None
    if native:
        if not native.is_file() or not os.access(native, os.X_OK):
            ap.error("--zlib-ng-native-bin must be an executable file")
        if args.zlib_ng or args.cramjam or args.zlib_ng_cli:
            ap.error("--zlib-ng-native-bin excludes the Python codec flags")
    python_cli = args.zlib_ng_cli.resolve() if args.zlib_ng_cli else None
    if python_cli:
        if not python_cli.is_file():
            ap.error("--zlib-ng-cli must be a Python script file")
        if args.zlib_ng or args.cramjam:
            ap.error("--zlib-ng-cli excludes the inline Python codec flags")
    if args.input and (not args.input.is_file() or args.input.stat().st_size < MIN_CORPUS_MIB * MIB):
        ap.error(f"--input must be a file of at least {MIN_CORPUS_MIB} MiB")
    if args.size_mib < MIN_CORPUS_MIB:
        ap.error(f"--size-mib must be at least {MIN_CORPUS_MIB}")
    if args.runs is not None and args.runs < 1:
        ap.error("--runs must be positive")
    inline_codecs = native is None and python_cli is None
    # Each cohort has qq, GNU gzip, one backend choice and any selected external encoders.
    count = 2 + len(reference_bins) + (len(python_probes(args)) if inline_codecs else 1)
    kind = schedule_kind(count)
    block = balance_block(count, kind)
    default_runs = ((MIN_COMPARISON_ROUNDS + block - 1) // block) * block
    runs = args.runs or default_runs
    ready = comparison_ready(runs, block)
    if args.comparison and not ready:
        ap.error(f"--comparison requires at least {MIN_COMPARISON_ROUNDS} rounds in complete blocks of "
                 f"{block} for {count} programs. "
                 f"Use --runs {default_runs} or omit --runs.")
    temp = None
    try:
        checkpoint(args.pause_file)
        affinity = isolation.affinity()
        host = isolation.host_info(affinity)
        topology, siblings = isolation.read_topology(affinity) if args.require_isolation else (None, ())
        if topology is not None:
            host[isolation.TOPOLOGY] = topology
        qq = pathlib.Path(args.qq_bin).resolve()
        if not qq.is_file():
            ap.error(f"qq compiler not found at {qq}")
        gzip_path = shutil.which("gzip")
        if not gzip_path:
            ap.error("gzip not found")
        # Keep PATH lookup valid when samples run in the staging directory.
        gzip = pathlib.Path(gzip_path).absolute()
        temp = pathlib.Path(tempfile.mkdtemp(prefix="qq-gzip-")).resolve()
        corpus = args.input.resolve() if args.input else temp / "mixed.bin"
        binary = temp / "qq-gzip"
        child_env = {"PATH": os.environ.get("PATH", os.defpath), "QQ_STD": str(ROOT / "std"), "TMPDIR": str(temp)}
        if os.environ.get("CARGO_TARGET_DIR"):
            child_env["CARGO_TARGET_DIR"] = os.environ["CARGO_TARGET_DIR"]
        harness = {"app": APP, "app-cli": APP.with_name("cli.qq"), "app-stream": APP.with_name("stream.qq"),
                   "runner": RUNNER, "flagship": ROOT / "bench/apps/flagship.py",
                   "release-check": ROOT / "bench/apps/release.py",
                   "receipt-validator": ROOT / "bench/verify_receipts.py", "direct-host": ROOT / "bench/direct_host.py",
                   "commands": APP.with_name("commands.py"), "measurements": APP.with_name("measurements.py"),
                   "measure": ROOT / "bench/measure.py", **isolation.SOURCE_FILES}
        if native:
            harness["included-adapter-source"] = APP.with_name("zlib_ng.c")
        if python_cli:
            harness["zlib-ng-cli"] = python_cli
        inspect_runtime = args.json is not None and sys.platform == "linux"
        if inspect_runtime:
            harness["runtime"] = ROOT / "bench/apps/runtime.py"
        pinned = {name: digest(path) for name, path in harness.items()}
        gzip_sha = digest(gzip)
        revision = source_revision() if args.json else None
        checkpoint(args.pause_file)
        gzip_version = probe_gzip(gzip, temp, child_env)
        qq_build = build_qq(qq, binary, child_env)
        checkpoint(args.pause_file)
        level = args.level
        if not args.input:
            make_corpus(corpus, args.size_mib, args.profile)
        checkpoint(args.pause_file)
        expected_sha, expected_size = digest(corpus), corpus.stat().st_size
        profile = "file" if args.input else args.profile
        if args.input:
            check_corpus(profile, expected_size)
        level_label = "unknown" if args.decode_archive else level
        print(f"input_bytes={expected_size} input_sha256={expected_sha} profile={profile} level={level_label}",
              flush=True)
        versions = dict(python=sys.version.split()[0], verifier_zlib=zlib.ZLIB_RUNTIME_VERSION, gzip=gzip_version)
        print(" ".join(f"{tool}={version}" for tool, version in versions.items()))
        print(f"host={host['platform']}", *(f"{name}_sha256={sha}" for name, sha in pinned.items()))
        source = corpus
        source_sha, source_size = expected_sha, expected_size
        gnu = [gzip, *gnu_args(corpus, level)]
        if args.decode:
            checkpoint(args.pause_file)
            if args.decode_archive:
                source = args.decode_archive.resolve()
            else:
                source = temp / "reference.gz"
                with source.open("wb") as f:
                    subprocess.run(gnu, cwd=temp, stdout=f, env=child_env, check=True)
            source_size = source.stat().st_size
            source_sha = verify(source, expected_sha, expected_size, concatenated=True)
            print(f"reference_gzip_bytes={source_size} reference_gzip_sha256={source_sha}")
            gnu = [gzip, *gnu_args(source, level, decode=True)]
        decoded_size = expected_size if args.decode else None
        output = temp / "qq.out"
        jobs = {"qq": ([binary, *native_args(source, output, level, decoded_size=decoded_size)], output, False)}
        gnu_job = (gnu, temp / "gnu.out", True)
        if not python_cli:
            jobs["gzip"] = gnu_job
        modules = {}
        if native:
            version = subprocess.check_output([native, "--version"], cwd=temp, env=child_env,
                                              text=True, timeout=30).strip()
            versions["zlib-ng-native"] = version
            print(f"zlib-ng-native version={version} executable={native}")
            output = temp / "zlib-ng-native.out"
            command = native_args(source, output, level, decoded_size=decoded_size)
            jobs["zlib-ng-native"] = ([native, *command], output, False)
        elif inline_codecs:
            versions.update(python_jobs(args, source, temp, jobs, modules, child_env))
        for flag, executable in reference_bins.items():
            label = references[flag]
            binary_path = pathlib.Path(executable).resolve(strict=True)
            suffix = "out" if args.decode else "gz"
            output = temp / f"{label}.{suffix}"
            command = native_args(source, output, level, decoded_size=decoded_size)
            jobs[label] = ([binary_path, *command], output, False)
        if python_cli:
            jobs["gzip"] = gnu_job
            versions["python-zlib-ng"] = zlib_ng_cli_job(python_cli, level, source, temp, jobs, modules, child_env)
        if len(jobs) != count:
            raise RuntimeError("benchmark programs differ from the round plan")
        operation = "decompress" if args.decode else "compress"
        print(f"operation={operation} rounds={runs} warmups=1 rss=separate-sampled-VmHWM "
              f"schedule={kind} order={'partial' if runs % block else 'balanced'} affinity={affinity or 'unknown'}")
        predecessor_scope = "within and across rounds" if kind == ROUND_TRANSITIONS else "within each round"
        print(f"Complete blocks balance predecessors {predecessor_scope}.")
        print("Timing includes startup and output open through close. The runner does not call fsync.")
        if os.name == "posix":
            print(f"All output files are verified at mode {OUTPUT_MODE:04o}.")
        print("The runner stages GNU gzip stdout and includes its rename in the time.")
        if inline_codecs:
            print("Inline Python codecs write to sibling files and the runner times their rename.")
        if native and args.decode:
            print("The native zlib-ng decoder receives the same decoded byte limit as qq.")
        if args.decode:
            print("qq streams into a temporary file and publishes it after verifying all members.")
            if args.flate2_rust_bin:
                print("The flate2 command receives the same decoded byte limit as qq. "
                      "The included flate2 decoder publishes atomically.")
        inputs = {name: pathlib.Path(cmd[0]) for name, (cmd, _, _) in jobs.items()}
        inputs.update({f"module-{key}": value for key, value in modules.items()})
        hashes = {name: digest(path) for name, path in inputs.items()}
        check_executables(jobs, hashes)
        for name, sha in hashes.items():
            print(f"component={name} sha256={sha}")
        if hashes["qq"] != qq_build["receipt"]["artifact_sha256"] or hashes["gzip"] != gzip_sha:
            raise RuntimeError("qq or gzip executable changed during preparation")
        checkpoint(args.pause_file)
        storage = measurement_storage(corpus, source, temp) if args.json else None
        runtime_paths = inputs.copy()
        runtime = capture_runtime(runtime_paths, cwd=temp, env=child_env) if inspect_runtime else None
        started = datetime.now(timezone.utc).isoformat()
        results = compare(jobs, runs, child_env, expected_sha, expected_size, args.decode,
                          atomic_stdout=True, pause_file=args.pause_file, siblings=siblings, host=host)
        finished = datetime.now(timezone.utc).isoformat()
        inputs.update(harness)
        hashes.update(pinned)
        if (digest(qq) != qq_build["compiler_sha256"]
                or any(hashes[name] != digest(path) for name, path in inputs.items())
                or digest(source) != source_sha or (args.decode and digest(corpus) != expected_sha)):
            raise RuntimeError("benchmark input, executable, harness or codec module changed during the run")
        checkpoint(args.pause_file)
        verdict = isolation.assess(results, host) if topology is not None else None
        if topology is not None and (topology, siblings) != isolation.read_topology(isolation.affinity()):
            raise RuntimeError("CPU topology or affinity changed during the run")
        if isolation.REPORT_SCHEMA == 3:
            print("Linux input blocks include program and library reads. Zero does not establish cache residency.")
        issue = isolation.input_read_issue(results, isolation.REPORT_SCHEMA) or isolation.memory_issue(results, verdict)
        eligible = issue is None and (verdict is None or isolation.qualified(verdict))
        if verdict is not None:
            print(COUNTER_NOTE + " These counters do not verify exclusive CPU placement.")
        summary = summary_rows(results, jobs, expected_size) if ready and eligible else None
        if args.json:
            if storage != measurement_storage(corpus, source, temp):
                raise RuntimeError("benchmark mounts changed during the run")
            report = dict(schema=isolation.REPORT_SCHEMA, schedule=kind, base_revision=revision, operation=operation,
                          profile=profile, level=None if args.decode_archive else args.level,
                          host=host, started_utc=started, finished_utc=finished,
                          block_size=block, balanced=runs % block == 0, runner_fsync=False,
                          atomic_gnu=True, storage=storage,
                          input=dict(path=str(corpus), bytes=expected_size, sha256=expected_sha),
                          timed_input=dict(path=str(source), bytes=source_size, sha256=source_sha),
                          tools=versions, qq=qq_build, sha256=hashes,
                          programs={name: dict(argv=list(map(str, cmd)), output=str(output), stdout=stdout)
                                    for name, (cmd, output, stdout) in jobs.items()},
                          **results, summary=summary)
            if verdict is not None:
                report[isolation.VERDICT] = verdict
            if inline_codecs:
                report["atomic_inline"] = True
            if runtime is not None:
                if runtime != capture_runtime(runtime_paths, cwd=temp, env=child_env):
                    raise RuntimeError("benchmark library dependencies changed during the run")
                report["runtime"] = runtime
            checkpoint(args.pause_file)
            write_report(args.json, report)
        # Display results only once the requested report is saved.
        if summary is not None:
            print_summary(summary, expected_size, args.decode)
        elif eligible:
            print(f"Smoke check passed. Use at least {MIN_COMPARISON_ROUNDS} rounds in complete blocks of {block} "
                  "for a comparison.")
        if args.json:
            print(f"report={args.json}")
        if issue:
            raise ValueError(issue)
        if not eligible:
            raise ValueError(f"Gzip failed the sibling CPU counter checks. {isolation.reason(verdict)}")
        if args.keep:
            print(f"artifacts={temp}")
        else:
            shutil.rmtree(temp)
    except MeasurementPaused as exc:
        print(exc, file=sys.stderr)
        if temp is not None:
            print(f"artifacts={temp}", file=sys.stderr)
        return 75
    except Exception as exc:
        print(f"gzip benchmark failed: {exc}", file=sys.stderr)
        if temp is not None:
            print(f"artifacts={temp}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
