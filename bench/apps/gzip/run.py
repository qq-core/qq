#!/usr/bin/env python3
"""Generate a mixed-entropy corpus and compare gzip compression or decompression."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import platform
import random
import shutil
import subprocess
import sys
import tempfile
import zlib
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[3]
APP = pathlib.Path(__file__).with_name("main.qq")
MIB = 1024 * 1024
CHUNK = MIB

sys.path.insert(0, str(ROOT / "bench"))
from apps.flagship import check_qq, digest, mount_identity, source_revision
from apps.gzip.measurements import (ROUND_TRANSITIONS, balance_block, compare, schedule_kind, summarize,
                                    verify, write_report)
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
    if size_mib < 200:
        raise ValueError("corpus must be at least 200 MiB")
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
    checks = ("root_unsafe_blocks", "root_uses_mem", "root_extern", "ownership_errors", "possible_leaks", "disproved")
    print(" ".join(f"{k}={safety[k]}" for k in (*checks, "reachable_trust_count", "reachable_extern_count")))
    receipt = binary.with_suffix(".json")
    argv = [qq, "build", "--release", "--receipt", receipt, "-o", binary, APP]
    build = subprocess.run(argv, env=child_env, capture_output=True, text=True)
    if build.returncode:
        raise RuntimeError(f"qq build failed: {build.stderr or build.stdout}")
    proof = json.loads(receipt.read_text())
    if (proof["release"] is not True or proof["target"] != "native" or proof["artifact_sha256"] != digest(binary)
            or proof["artifact_bytes"] != binary.stat().st_size or compiler_sha != digest(qq)):
        raise RuntimeError("qq compiler changed or the release binary differs from its receipt")
    print(f"qq={qq} compiler={proof['compiler']} target={proof['target']} release=yes compiler_sha256={compiler_sha} "
          f"source_sha256={proof['source_sha256']} artifact_sha256={proof['artifact_sha256']}")
    return dict(argv=list(map(str, argv)), compiler_sha256=compiler_sha, receipt=proof,
                safety={key: safety[key] for key in checks})


def python_codec(codec, level, decode):
    if codec == "cramjam":
        method = "decompress_into(a,b)" if decode else f"compress_into(a,b,{level})"
        return f"""import sys
import cramjam
a=cramjam.File(sys.argv[1])
b=cramjam.File(sys.argv[2],write=True,truncate=True)
cramjam.gzip.{method}
"""
    module = "import zlib" if codec == "zlib" else "from zlib_ng import zlib_ng as zlib"
    if decode:
        create = "decompressobj(31)"
        body = """\
 while q:=a.read(65535):
  while q:
   if c.eof: c=zlib.decompressobj(31)
   b.write(c.decompress(q))
   q=c.unused_data
 if not c.eof: raise EOFError("incomplete gzip data")
"""
    else:
        create = f"compressobj({level},zlib.DEFLATED,31)"
        body = """\
 while q:=a.read(65535):
  b.write(c.compress(q))
 b.write(c.flush())
"""
    return f"""import sys
{module}
c=zlib.{create}
with open(sys.argv[1],'rb') as a,open(sys.argv[2],'wb') as b:
{body}"""


def python_jobs(args, source, temp, jobs, modules, child_env):
    # Resolve extensions exactly as the timed programs do, including their working directory.
    probes = {"zlib": "import zlib as native\nprint(native.ZLIB_RUNTIME_VERSION)"}
    if args.zlib_ng:
        probes["zlib-ng"] = ("from zlib_ng import __version__, zlib_ng as native\n"
                             "print(__version__, native.ZLIBNG_VERSION)")
    if args.cramjam:
        probes["cramjam"] = ("import cramjam\nfrom cramjam import cramjam as native\n"
                             "print(cramjam.__version__, cramjam.backend)")
    versions = {}
    for codec, probe in probes.items():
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
        jobs[f"python-{codec}"] = ([*python, script, source, output], output, False)
        versions[f"python-{codec}"] = version
    return versions


def zlib_ng_cli_job(cli, level, source, temp, jobs, modules, child_env):
    command = [pathlib.Path(sys.executable).resolve(), "-BI", cli]
    identity = json.loads(subprocess.check_output([*command, "--identity"], cwd=temp, env=child_env, timeout=30))
    modules["zlib-ng"] = pathlib.Path(identity["extension"]).resolve(strict=True)
    print("python-zlib-ng", json.dumps(identity, sort_keys=True))
    output = temp / "zlib-ng.out"
    jobs["python-zlib-ng"] = ([*command, source, output, level], output, False)
    return identity


def cpu_model():
    try:
        with open("/proc/cpuinfo", encoding="utf8") as cpuinfo:
            for line in cpuinfo:
                if line.startswith("model name"):
                    return line.partition(":")[2].strip()
    except OSError:
        pass
    return platform.processor() or None


def governor(cpu):
    path = pathlib.Path(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_governor")
    try:
        return path.read_text().strip()
    except OSError:
        return None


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
    return storage


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--size-mib", type=int, default=200)
    ap.add_argument("--profile", choices=("mixed", "history", "ndjson"), default="mixed",
                    help="ndjson rounds the requested size up to a complete record")
    ap.add_argument("--input", type=pathlib.Path, help="use an existing file of at least 200 MiB")
    ap.add_argument("--runs", type=int, help="default to full balanced blocks covering at least nine rounds")
    ap.add_argument("--level", type=int, choices=(1, 6, 9), default=6)
    ap.add_argument("--qq-bin", default=str(ROOT / "bin" / "qq"))
    decode_reference = "flate2-rust"
    references = {
        decode_reference: "flate2-rust-backend",
        "flate2-zng": "flate2-zlib-ng",
        "klauspost": "klauspost-compress",
        "zig": "zig-flate",
    }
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
    ap.add_argument("--keep", action="store_true", help="keep generated corpus and outputs")
    args = ap.parse_args()
    if args.json is not None and os.path.lexists(args.json):
        ap.error(f"report already exists at {args.json}")
    if args.decode and (args.zlib_ng_cli or any(getattr(args, key.replace("-", "_") + "_bin")
                                               for key in references if key != decode_reference)):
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
    if args.input and (not args.input.is_file() or args.input.stat().st_size < 200 * MIB):
        ap.error("--input must be a file of at least 200 MiB")
    if args.size_mib < 200:
        ap.error("--size-mib must be at least 200")
    if args.runs is not None and args.runs < 1:
        ap.error("--runs must be positive")
    qq = pathlib.Path(args.qq_bin).resolve()
    if not qq.is_file():
        ap.error(f"qq compiler not found at {qq}")
    gzip_path = shutil.which("gzip")
    if not gzip_path:
        ap.error("gzip not found")
    # Keep PATH lookup valid when samples run in the staging directory.
    gzip = pathlib.Path(gzip_path).absolute()
    temp = pathlib.Path(tempfile.mkdtemp(prefix="qq-gzip-"))
    corpus = args.input.resolve() if args.input else temp / "mixed.bin"
    binary = temp / "qq-gzip"
    try:
        child_env = {"PATH": os.environ.get("PATH", os.defpath), "QQ_STD": str(ROOT / "std"), "TMPDIR": str(temp)}
        if os.environ.get("CARGO_TARGET_DIR"):
            child_env["CARGO_TARGET_DIR"] = os.environ["CARGO_TARGET_DIR"]
        harness = {"app": APP, "runner": pathlib.Path(__file__), "flagship": ROOT / "bench/apps/flagship.py",
                   "measurements": APP.with_name("measurements.py"), "measure": ROOT / "bench/measure.py"}
        if native:
            harness["included-adapter-source"] = APP.with_name("zlib_ng.c")
        if python_cli:
            harness["zlib-ng-cli"] = python_cli
        inspect_runtime = args.json is not None and sys.platform == "linux"
        if inspect_runtime:
            harness["runtime"] = ROOT / "bench/apps/runtime.py"
        pinned = {name: digest(path) for name, path in harness.items()}
        revision = source_revision() if args.json else None
        qq_build = build_qq(qq, binary, child_env)
        level = str(args.level)
        if not args.input:
            make_corpus(corpus, args.size_mib, args.profile)
        expected_sha, expected_size = digest(corpus), corpus.stat().st_size
        profile = "file" if args.input else args.profile
        level_label = "unknown" if args.decode_archive else level
        print(f"input_bytes={expected_size} input_sha256={expected_sha} profile={profile} level={level_label}",
              flush=True)
        versions = dict(python=sys.version.split()[0], verifier_zlib=zlib.ZLIB_RUNTIME_VERSION,
                        gzip=subprocess.check_output([gzip, "--version"], text=True,
                                                     cwd=temp, env=child_env).splitlines()[0])
        print(" ".join(f"{tool}={version}" for tool, version in versions.items()))
        host = platform.platform()
        print(f"host={host}", *(f"{name}_sha256={sha}" for name, sha in pinned.items()))
        source = corpus
        source_sha, source_size = expected_sha, expected_size
        gnu = [gzip, "-n", f"-{level}", "-c", "--", corpus]
        if args.decode:
            if args.decode_archive:
                source = args.decode_archive.resolve()
            else:
                source = temp / "reference.gz"
                with source.open("wb") as f:
                    subprocess.run(gnu, cwd=temp, stdout=f, env=child_env, check=True)
            source_size = source.stat().st_size
            source_sha = verify(source, expected_sha, expected_size, concatenated=True)
            print(f"reference_gzip_bytes={source_size} reference_gzip_sha256={source_sha}")
            qq_cmd = [binary, "-d", source, temp / "qq.out", str(expected_size)]
            gnu = [gzip, "-dc", "--", source]
        else:
            qq_cmd = [binary, source, temp / "qq.out", level]
        jobs = {"qq": (qq_cmd, temp / "qq.out", False)}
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
            command = ["-d", source, output, str(expected_size)] if args.decode else [source, output, level]
            jobs["zlib-ng-native"] = ([native, *command], output, False)
        elif not python_cli:
            versions.update(python_jobs(args, source, temp, jobs, modules, child_env))
        for flag, label in references.items():
            executable = getattr(args, flag.replace("-", "_") + "_bin")
            if executable:
                binary_path = pathlib.Path(executable).resolve(strict=True)
                suffix = "out" if args.decode else "gz"
                output = temp / f"{label}.{suffix}"
                command = ["-d", source, output, str(expected_size)] if args.decode else [corpus, output, level]
                jobs[label] = ([binary_path, *command], output, False)
        if python_cli:
            jobs["gzip"] = gnu_job
            versions["python-zlib-ng"] = zlib_ng_cli_job(python_cli, level, source, temp, jobs, modules, child_env)
        operation = "decompress" if args.decode else "compress"
        kind = schedule_kind(len(jobs))
        block = balance_block(len(jobs), kind)
        runs = args.runs or ((9 + block - 1) // block) * block
        affinity = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None
        print(f"operation={operation} rounds={runs} warmups=1 rss=separate-sampled-VmHWM "
              f"schedule={kind} order={'partial' if runs % block else 'balanced'} affinity={affinity or 'unknown'}")
        predecessor_scope = "within and across rounds" if kind == ROUND_TRANSITIONS else "within each round"
        print(f"Complete blocks balance predecessors {predecessor_scope}.")
        print("Timing includes startup and output open through close. The runner does not call fsync.")
        atomic_stdout = native is not None or python_cli is not None
        if atomic_stdout:
            print("The runner stages GNU gzip stdout and includes its rename in the time.")
        else:
            print("qq publishes atomically, gzip writes to redirected stdout and Python bindings write files directly.")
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
        for name, sha in hashes.items():
            print(f"component={name} sha256={sha}")
        if hashes["qq"] != qq_build["receipt"]["artifact_sha256"]:
            raise RuntimeError("qq executable changed after build")
        storage = measurement_storage(corpus, source, temp) if args.json else None
        runtime_paths = inputs.copy()
        runtime = capture_runtime(runtime_paths, cwd=temp, env=child_env) if inspect_runtime else None
        started = datetime.now(timezone.utc).isoformat()
        results = compare(jobs, runs, child_env, expected_sha, expected_size, args.decode, atomic_stdout=atomic_stdout)
        finished = datetime.now(timezone.utc).isoformat()
        inputs.update(harness)
        hashes.update(pinned)
        if (digest(qq) != qq_build["compiler_sha256"]
                or any(hashes[name] != digest(path) for name, path in inputs.items())
                or digest(source) != source_sha or (args.decode and digest(corpus) != expected_sha)):
            raise RuntimeError("benchmark input, executable, harness or codec module changed during the run")
        summary = summarize(results, jobs, expected_size, args.decode) if runs >= 9 else None
        if summary is None:
            print("Smoke check passed. Use at least nine rounds for a comparison.")
        if args.json:
            if storage != measurement_storage(corpus, source, temp):
                raise RuntimeError("benchmark mounts changed during the run")
            report = dict(schema=2, schedule=kind, base_revision=revision, operation=operation, profile=profile,
                          level=None if args.decode_archive else args.level,
                          host=dict(platform=host, cpu_model=cpu_model(), affinity=affinity,
                                    governors=[governor(cpu) for cpu in affinity] if affinity else None),
                          started_utc=started, finished_utc=finished,
                          block_size=block, balanced=runs % block == 0, runner_fsync=False,
                          atomic_gnu=atomic_stdout, storage=storage,
                          input=dict(path=str(corpus), bytes=expected_size, sha256=expected_sha),
                          timed_input=dict(path=str(source), bytes=source_size, sha256=source_sha),
                          tools=versions, qq=qq_build, sha256=hashes,
                          programs={name: dict(argv=list(map(str, cmd)), output=str(output), stdout=stdout)
                                    for name, (cmd, output, stdout) in jobs.items()},
                          **results, summary=summary)
            if runtime is not None:
                if runtime != capture_runtime(runtime_paths, cwd=temp, env=child_env):
                    raise RuntimeError("benchmark library dependencies changed during the run")
                report["runtime"] = runtime
            write_report(args.json, report)
            print(f"report={args.json}")
        if args.keep:
            print(f"artifacts={temp}")
        else:
            shutil.rmtree(temp)
    except Exception as exc:
        print(f"gzip benchmark failed: {exc}", file=sys.stderr)
        print(f"artifacts={temp}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
