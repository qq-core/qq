"""Verify gzip outputs and record independent timing and memory samples."""

import hashlib
import json
import os
import pathlib
import stat
import statistics
import subprocess
import sys
import tempfile
import zlib
from contextlib import contextmanager, nullcontext
from fractions import Fraction

from apps.driver_inputs import SHARED
from apps.flagship import (APPS, digest, mount_identity, order, pause_reason, rss_page_size, valid_mount_records,
                           valid_rss, vmhwm)
from apps.gzip import isolation
from apps.gzip.commands import inline_stage
from measure import round_orders

MIB = 1024 * 1024
CHUNK = MIB
MIN_CORPUS_MIB = 200
PROFILES = ("mixed", "history", "ndjson")
OUTPUT_UMASK = 0o077
OUTPUT_MODE = 0o600
MIN_COMPARISON_ROUNDS = 9
WILLIAMS = "williams"
ROUND_TRANSITIONS = "round-transitions"
_TRANSITION_CYCLES = {3: 6, 4: 12}


def driver_inputs(runner, native, python_cli, inspect_runtime):
    bench = runner.parents[2]
    files = {name: bench / path for name, path in SHARED.items()}
    for index, name in enumerate(APPS["gzip"]):
        key = "app" if index == 0 else f"app-{name.removesuffix('.qq')}"
        files[key] = runner.parent / name
    files.update(runner=runner, commands=runner.with_name("commands.py"),
                 measurements=runner.with_name("measurements.py"), **isolation.SOURCE_FILES)
    if native:
        files["included-adapter-source"] = runner.with_name("zlib_ng.c")
    if python_cli:
        files["zlib-ng-cli"] = python_cli
    # The runtime key also promises a live library record in Linux reports.
    files["runtime" if inspect_runtime else "runtime-source"] = bench / "apps/runtime.py"
    return files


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


def check_storage(mounts, *, same_input, generated_input, generated_archive):
    if (not isinstance(mounts, dict) or set(mounts) != {"input", "timed_input", "output"}
            or not valid_mount_records(m for m in mounts.values() if m is not None)):
        raise ValueError("invalid gzip mount metadata")
    # Generated files share the fresh output directory. Compression reads the original input directly.
    original, timed, output = mounts["input"], mounts["timed_input"], mounts["output"]
    if same_input:
        shared = [original, timed, output if generated_input else None]
    else:
        shared = [output, original if generated_input else None, timed if generated_archive else None]
    if len({mount["mount_id"] for mount in shared if mount is not None}) > 1:
        raise ValueError("inconsistent mounts for gzip files")


def check_corpus(profile, size):
    if profile not in (*PROFILES, "file") or size < MIN_CORPUS_MIB * MIB:
        raise ValueError("invalid gzip corpus profile or size")
    # NDJSON finishes its last record. The other generators stop at a whole MiB.
    if profile in ("mixed", "history") and size % MIB:
        raise ValueError("gzip corpus size differs from the generator")


class MeasurementPaused(Exception):
    pass


def checkpoint(pause_file):
    if reason := pause_reason(pause_file):
        raise MeasurementPaused(f"gzip benchmark {reason}")


def schedule_kind(count):
    return ROUND_TRANSITIONS if count in _TRANSITION_CYCLES else WILLIAMS


def balance_block(count, kind):
    if kind == ROUND_TRANSITIONS:
        return _TRANSITION_CYCLES[count]
    return count * (1 + count % 2)


def comparison_ready(runs, block):
    return runs >= MIN_COMPARISON_ROUNDS and runs % block == 0


def schedule(programs, runs, kind):
    if kind == ROUND_TRANSITIONS:
        yield from round_orders(programs, runs, warmup=1)
    else:
        for number in range(-1, runs):
            yield tuple(order(programs, number))


@contextmanager
def staged_output(output, *, replace=True):
    prefix = f".{output.name}." if replace else ".qq-gzip-report."
    stream = tempfile.NamedTemporaryFile(mode="wb", prefix=prefix, dir=output.parent, delete=False)
    stage = pathlib.Path(stream.name)
    try:
        with stream:
            yield stream
        if replace:
            stage.replace(output)
            stage = None
        else:
            os.link(stage, output)
    finally:
        if stage is not None:
            stage.unlink(missing_ok=True)


def run_job(name, job, child_env, *, observe=False, atomic_stdout=False, siblings=()):
    cmd, output, to_stdout = job
    stage = inline_stage(output) if tuple(cmd[1:3]) == ("-B", "-c") else None
    if stage is not None and (to_stdout or pathlib.Path(cmd[-1]) != stage or os.path.lexists(stage)):
        raise ValueError(f"{name} has an invalid or occupied staging path")
    output.unlink(missing_ok=True)
    stream = output if to_stdout else pathlib.Path(os.devnull)
    timing = {}
    try:
        with nullcontext() if observe else isolation.timing(timing, siblings):
            with (staged_output(output) if to_stdout and atomic_stdout else stream.open("wb")) as f:
                if observe:
                    done, peak = vmhwm(cmd, cwd=output.parent, stdout=f, env=child_env, timeout=600)
                else:
                    done = subprocess.run(cmd, cwd=output.parent, stdout=f, stderr=subprocess.PIPE, env=child_env,
                                          timeout=600)
                    peak = None
                if done.returncode:
                    raise RuntimeError(f"{name} failed with {done.returncode}: {done.stderr.decode(errors='replace')}")
            if stage is not None:
                stage.replace(output)
    except BaseException:
        if stage is not None:
            stage.unlink(missing_ok=True)
        raise
    info = output.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise RuntimeError(f"{name} did not publish a separate regular file")
    return info.st_size, timing, peak


def verify(path: pathlib.Path, expected_sha: str, expected_size: int, *,
           concatenated: bool = False) -> tuple[str, int]:
    decoder = zlib.decompressobj(31)
    members = 1
    h = hashlib.sha256()
    archive = hashlib.sha256()
    total = 0
    # zlib copies the unread suffix into unused_data at every member boundary.
    read_size = min(CHUNK, 32 * 1024) if concatenated else CHUNK
    with path.open("rb") as f:
        while block := f.read(read_size):
            archive.update(block)
            while block:
                if decoder.eof:
                    if not concatenated:
                        raise RuntimeError(f"trailing gzip data in {path.name}")
                    decoder = zlib.decompressobj(31)
                    members += 1
                plain = decoder.decompress(block, min(CHUNK, expected_size - total + 1))
                block = decoder.unused_data if decoder.eof else decoder.unconsumed_tail
                total += len(plain)
                if total > expected_size:
                    raise RuntimeError(f"oversized decoded data in {path.name}")
                h.update(plain)
    if not decoder.eof:
        raise RuntimeError(f"incomplete gzip data in {path.name}")
    if total != expected_size or h.hexdigest() != expected_sha:
        raise RuntimeError(f"decoded output mismatch for {path.name}: {total} bytes, sha256 {h.hexdigest()}")
    return archive.hexdigest(), members


def compare(jobs, runs, child_env, expected_sha, expected_size, decode, *, atomic_stdout=False, pause_file=None,
            siblings=(), host=None):
    if host is None:
        host = isolation.host_info(isolation.affinity())
    # The driver also opens output files for stdout adapters.
    prior = os.umask(OUTPUT_UMASK) if os.name == "posix" else None
    try:
        return _compare(jobs, runs, child_env, expected_sha, expected_size, decode,
                        atomic_stdout, prior is not None, pause_file, siblings, host)
    finally:
        if prior is not None:
            os.umask(prior)


def _compare(jobs, runs, child_env, expected_sha, expected_size, decode, atomic_stdout, posix_modes, pause_file,
             siblings, host):
    warmup, rounds, sizes = [], [], {}
    check_placement = isolation.placement_check(host)
    for number, names in enumerate(schedule(tuple(jobs), runs, schedule_kind(len(jobs)))):
        row = []
        # A separate observed warmup leaves the process timer free of RSS sampling.
        for name in names:
            checkpoint(pause_file)
            output = jobs[name][1]
            check_placement()
            size, timing, peak = run_job(name, jobs[name], child_env, observe=number == 0,
                                         atomic_stdout=atomic_stdout, siblings=siblings)
            check_placement()
            if decode:
                if size != expected_size or (sha := digest(output)) != expected_sha:
                    raise RuntimeError(f"{name} decoded different bytes")
            else:
                sha, _ = verify(output, expected_sha, expected_size)
            if sizes.setdefault(name, size) != size:
                raise RuntimeError(f"{name} output size varied across runs")
            sample = dict(program=name, output_bytes=size, output_sha256=sha)
            if posix_modes:
                mode = stat.S_IMODE(output.stat().st_mode)
                if mode != OUTPUT_MODE:
                    raise RuntimeError(f"{name} output mode {mode:04o}, expected {OUTPUT_MODE:04o}")
                sample["output_mode"] = f"{mode:04o}"
            if number == 0:
                if not valid_rss(peak, rss_page_size(host), limit=1 << 63):
                    raise ValueError(f"warmup {name} invalid VmHWM")
                warmup.append(dict(**sample, vmhwm_kib=peak))
                print(f"warmup {name} sampled_VmHWM_KiB={peak or 'unavailable'} verified=yes", flush=True)
            else:
                row.append(dict(**sample, **timing))
                print(f"round={number} {name} output_bytes={size} wall_ns={timing['wall_ns']} verified=yes", flush=True)
        if number:
            rounds.append(row)
    checkpoint(pause_file)
    results = dict(warmup=warmup, rounds=rounds)
    if posix_modes:
        results["output_umask"] = f"{OUTPUT_UMASK:04o}"
    return results


def wall_times(rounds):
    # Each validated round contains one sample per program, in a rotating order.
    times = {}
    for row in rounds:
        for sample in row:
            times.setdefault(sample["program"], []).append(sample["wall_ns"])
    return times


def paired_times(rounds):
    times = wall_times(rounds)
    qq = times.pop("qq")
    return {name: float(statistics.median(Fraction(q, r) for q, r in zip(qq, refs, strict=True)))
            for name, refs in times.items()}


def summary_rows(results, programs, expected_size):
    warmup = {row["program"]: row for row in results["warmup"]}
    times = wall_times(results["rounds"])
    rows = {}
    for name in programs:
        q1, median, q3 = statistics.quantiles(times[name], n=4, method="inclusive")
        rows[name] = dict(output_bytes=warmup[name]["output_bytes"], q1_wall_ns=q1, median_wall_ns=median,
                          q3_wall_ns=q3, bytes_per_second=1e9 * expected_size / median,
                          vmhwm_kib=warmup[name]["vmhwm_kib"])
    return rows


def compression_size_comparison(summary):
    """Use each reference's archive size as the denominator for the 1% size limit."""
    limit = 1
    encoded = summary["qq"]["output_bytes"]
    references = {}
    for name, row in summary.items():
        if name == "qq":
            continue
        size = row["output_bytes"]
        diff = encoded - size
        references[name] = dict(qq_minus_reference_bytes=diff, qq_relative_pct=100 * diff / size,
                                within_limit=100 * abs(diff) <= limit * size)
    if not references:
        raise ValueError("Compression size comparison needs a reference")
    return dict(limit_percent=limit, references=references,
                all_references_within_limit=all(row["within_limit"] for row in references.values()))


def print_summary(summary, expected_size, decode, rounds):
    paired = paired_times(rounds)
    references = {} if decode else compression_size_comparison(summary)["references"]
    for name, row in summary.items():
        size, peak = row["output_bytes"], row["vmhwm_kib"]
        median, speed = row["median_wall_ns"], row["bytes_per_second"]
        ratio = "" if decode else f" ratio={size / expected_size:.9f}"
        relative = "" if name == "qq" else f" median_qq_over_reference_time={paired[name]:.6g}"
        print(f"median {name} output_bytes={size}{ratio} wall_s={median / 1e9:.6f} "
              f"MB_s={speed / 1e6:.2f} MiB_s={speed / MIB:.2f} "
              f"sampled_VmHWM_KiB={peak or 'unavailable'}{relative} verified=all")
        if name in references:
            ref = references[name]
            print(f"reference={name} qq_minus_reference_bytes={ref['qq_minus_reference_bytes']:+d} "
                  f"qq_relative_pct={ref['qq_relative_pct']:+.6f} qq_within_1pct={ref['within_limit']}")


def write_report(path, data):
    payload = (json.dumps(data, indent=2, allow_nan=False) + "\n").encode()
    with staged_output(path, replace=False) as file:
        file.write(payload)
