#!/usr/bin/env python3
"""Verify direct and MIR artifacts for whole programs and standard library workloads."""
import argparse
from contextlib import closing
import gzip
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
from typing import NamedTuple

from apps.data import fixtures as data_cases
from apps.hash.fixtures import reference as hash_manifest
from apps.http.check import connection, send, totals, usage
from apps.http.load import port_line
from direct_host import SOURCE_FACTS, direct_runner, matches_target, source_facts, unique_fields
from direct_linux import TARGETS
from qq_profile import build as profile_build
from stdlib_cases.core_data_gfx_ui import cases_core_data_gfx_ui
from stdlib_cases.fs_path_time import cases_fs_path_time
from stdlib_cases.h2_hpack_ws import cases_h2_hpack_ws
from stdlib_cases.parsers import cases_parsers
from stdlib_cases.png_gzip_tar import cases_png_gzip_tar
from stdlib_cases.serde_containers import cases_serde_containers
from stdlib_cases.text_formats_w2 import cases_text_formats_w2
from stdlib_cases.wave3 import cases_wave3
from test_x64_mixed_params import EXPECTED as MIXED_OUTPUT, SOURCE as MIXED_SOURCE
from verify_output import parse_elf64_text
from verify_receipts import KEYS, build_probe, check_receipt_schema, replay_counts

ROOT = Path(__file__).resolve().parents[1]
NATIVE = (*TARGETS, "x86_64-windows", "aarch64")
PORTABLE = (*NATIVE, "wasm32")
WASI = "wasm32-wasi"
AARCH64_TARGETS = ("aarch64-linux", "aarch64")
WASI_TARGETS = (*AARCH64_TARGETS, WASI)
ATOMIC_SOURCE = "bench/sync_atomic.qq"
DATA_SOURCE = "bench/apps/data/data.qq"
# Exercise success, failure, wide offsets and the atomic fallback in the dev profile too.
DEV_MIR = {"bench/apps/gzip/main.qq", "bench/apps/terrain/terrain.qq", "bench/fs_wide_seek.qq", ATOMIC_SOURCE,
           MIXED_SOURCE, DATA_SOURCE}
# These cases use mutexes or directory operations missing from the WASI runtime.
NO_WASI = {"fs_path_os_io_adversarial_w2", "context_chain_w3", "bufio_adversarial_w3", "glob_adversarial_w3"}
HOSTED = (*PORTABLE, WASI)

# Verify all five native targets. Execute on Linux and add WASI where the runtime supports the workload.
APPS = (
    ("bench/apps/reports/reports.qq", HOSTED),
    ("examples/kernel_rv32.qq", ("riscv32-raw",)),
    ("examples/web_ui.qq", ("web",)),
    (DATA_SOURCE, (*NATIVE, WASI)),
    ("bench/apps/gzip/main.qq", NATIVE),
    ("bench/apps/hash/hash.qq", NATIVE),
    ("bench/apps/http/http.qq", NATIVE),
    ("bench/apps/rg/search.qq", NATIVE),
    ("bench/apps/stacks/stacks.qq", (*NATIVE, WASI)),
    ("bench/apps/terrain/terrain.qq", HOSTED),
    ("bench/links/links.qq", NATIVE),
)


class OutputFile(NamedTuple):
    expected: bytes
    initial: bytes | None = None


class Sample(NamedTuple):
    args: tuple
    stdout: bytes = b""
    stderr: bytes = b""
    status: int = 0
    cwd: Path | None = None
    output: OutputFile | None = None
    server: bool = False
    sandbox: Path | None = None


def app_samples(tmp, source):
    # Keep the file inputs independent of the implementation under test.
    path = tmp / "input"
    if source == DATA_SOURCE:
        event = '{"service":1,"region":"eu","status":200,"latency_ms":750,"bytes":6,"note":"z"}'
        data_cases.small(tmp, data_cases.POLICY, ["1,eu,500,3,4,a&b", "bad"], [event])
        boundary = tmp / "record-cap"
        args = ("keyed", *data_cases.INPUTS)
        return (Sample(args, data_cases.reference(tmp), cwd=tmp),
                Sample(args, data_cases.record_cap(boundary), cwd=boundary))
    if source == "bench/apps/hash/hash.qq":
        tree = tmp / "tree"
        tree.mkdir()
        (tree / "z").write_bytes(b"a\0b")
        (tree / "a").write_bytes(b"")
        return (Sample(("tree", "output", "1", "--no-fsync"), cwd=tmp, output=OutputFile(hash_manifest(tree)[0])),)
    if source == "bench/apps/rg/search.qq":
        # Anchor the regex in the first read and split "hit" across the next two. Resume at the next line,
        # count the unterminated final match and discard binary files even on a late NUL.
        prefix = b"z" + b"x" * (2 * 65536 - 2)
        (tmp / "f").write_bytes(prefix + b"hit\nzhit zhit\nskip\nzhit")
        (tmp / "bin").write_bytes(b"zhit\n\0")
        (tmp / "late").write_bytes(prefix + b"hit\nzhit\n\0")
        return (Sample(("1", "fixed", "hit"), b"./f\x003\n", cwd=tmp),
                Sample(("1", "regex", "^zx*hit$"), b"./f\x002\n", cwd=tmp))
    if source == "bench/apps/http/http.qq":
        return (Sample(("1",), cwd=tmp, server=True),)
    if source == "bench/apps/reports/reports.qq":
        # Permute consecutive latencies across the sign bit and just below 2^64.
        # The two larger routes exercise both exact percentile ranks and rounding up.
        half, limit, size = 1 << 63, 1 << 64, (1 << 57) + 3
        rows = ["z\t500\t9\t30\na\t200\t4\t10\nz\t200\t2\t20\n"]
        for i in range(101):
            rows.append(f"c\t{500 - i % 2}\t{size}\t{limit - 101 + 37 * i % 101}\n")
            if i < 100:
                rows.append(f"b\t{499 + i % 2}\t{size}\t{half - 50 + 37 * i % 100}\n")
        data = "".join(rows).encode()
        expected = ("a\t1\t0\t4\t10\t10\t10\n"
                    f"b\t100\t50\t{100 * size}\t{half - 1}\t{half + 44}\t{half + 48}\n"
                    f"c\t101\t51\t{101 * size}\t{limit - 51}\t{limit - 6}\t{limit - 2}\n"
                    "z\t2\t1\t11\t20\t30\t30\n").encode()
    elif source == "bench/apps/stacks/stacks.qq":
        # Two leaves share an unsampled parent. A sibling starts with the same bytes as that parent.
        wide = 1 << 63
        data = f"b;x 2\nb 3\na 1\nb;x 4\nb;y;hot loop {wide}\nb;yy 7\nb;y;z 5\n".encode()
        expected = (f"a\t1\t1\nb\t{wide + 21}\t3\nb;x\t6\t6\nb;y\t{wide + 5}\t0\n"
                    f"b;y;hot loop\t{wide}\t{wide}\nb;y;z\t5\t5\nb;yy\t7\t7\n").encode()
    elif source == "bench/apps/terrain/terrain.qq":
        # The top-right path takes the cheap detour. The right edge crosses the bucket cycle.
        # Wrapping that edge into the next row would reach the isolated bottom-left cell.
        unreachable = 0xFFFF_FFFF
        data = struct.pack("<II12B", 3, 4,
                           1, 9, 1,
                           1, 1, 1,
                           0, 0, 9,
                           1, 0, 1)
        expected = struct.pack("<12I",
                               0, 9, 4,
                               1, 2, 3,
                               unreachable, unreachable, 12,
                               unreachable, unreachable, 13)
    elif source == "bench/apps/gzip/main.qq":
        # Exceeding the total limit after the first member must preserve the previous file.
        path.write_bytes(gzip.compress(b"ab", mtime=0) + gzip.compress(b"cde", mtime=0))
        limit_error = b"qq-gzip: decoded byte limit exceeded\n"
        extract = ("-d", path.name, "output")
        previous = b"previous output\n"
        return (Sample(("-t", path.name, "5"), cwd=tmp),
                Sample(("-t", path.name, "4"), cwd=tmp, stderr=limit_error, status=1),
                Sample((*extract, "5"), cwd=tmp, output=OutputFile(b"abcde", previous)),
                Sample((*extract, "4"), cwd=tmp, stderr=limit_error, status=1,
                       output=OutputFile(previous, previous)))
    elif source == "bench/links/links.qq":
        data = b"<a href='/a&amp;b'>x<b>y</b></a>"
        expected = b'{"links":[{"href":"/a&b","attrs":{},"text":"xy"}],"fields":[]}\n'
    else:
        raise ValueError(f"no runtime sample for {source}")
    path.write_bytes(data)
    return (Sample((path.name,), expected, cwd=tmp),)


def programs(tmp):
    for source, targets in APPS:
        kind = "app" if source.startswith("bench/") else "example"
        folder = tmp / Path(source).parent.name
        if kind == "app":
            folder.mkdir()
        yield kind, source, targets, app_samples(folder, source) if kind == "app" else ()
    yield "abi", MIXED_SOURCE, (*TARGETS, WASI), (Sample((), MIXED_OUTPUT),)
    folder = tmp / "fs_wide_seek"
    folder.mkdir()
    (folder / "wide-seek-input").write_bytes(b"abcdefghijk")
    yield "std", "bench/fs_wide_seek.qq", (*NATIVE, WASI), (Sample((), cwd=folder),)
    yield "std", ATOMIC_SOURCE, HOSTED, (Sample((), b"4\n7\n8\n8\n8\n11\n23\n"),)
    for suite in (cases_serde_containers, cases_core_data_gfx_ui, cases_parsers, cases_h2_hpack_ws,
                  cases_png_gzip_tar, cases_text_formats_w2, cases_wave3, cases_fs_path_time):
        cases = suite()
        if not cases:
            raise ValueError(f"empty standard library suite {suite.__name__}")
        for case in cases:
            source = tmp / f"{case.name}.qq"
            sandbox = tmp / case.name
            source.write_text(case.source(sandbox), encoding="utf-8")
            targets = PORTABLE if case.name in NO_WASI else HOSTED
            yield "std", source, targets, (Sample(case.args, b"OK\n", sandbox=sandbox),)


def mixed_bounds(target, release):
    if target == WASI:
        trap = b"qq trap 0x00000005\n"
    elif release:
        site, = (n for n, line in enumerate(MIXED_SOURCE.read_bytes().splitlines(), 1) if b"text[i]" in line)
        trap = f"qq trap 0x05 (bounds) at {MIXED_SOURCE.name}:{site}\n".encode()
    else:
        trap = b"qq trap 0x05\n"
    return Sample(("bounds",), stderr=trap, status=1)


def configurations(source, targets, fixture, live, *, dev_targets=()):
    for target in targets:
        atomic = source == ATOMIC_SOURCE and target in AARCH64_TARGETS
        dev = atomic or source == MIXED_SOURCE or (target == "x86_64-linux" and source in DEV_MIR)
        for release in ((False, True) if dev or target in dev_targets else (True,)):
            samples = fixture if target in live else ()
            if samples and source == MIXED_SOURCE:
                samples = (*samples, mixed_bounds(target, release))
            yield target, release, samples


def wasi_configurations(source, fixture):
    # Pair each executable Wasm profile with a Linux artifact for the same source facts.
    reference = "aarch64-linux"
    live = (WASI,) if fixture else ()
    dev = (reference, WASI) if fixture else ()
    rows = tuple(configurations(source, WASI_TARGETS, fixture, live, dev_targets=dev))
    missing = {(target, release) for target in dev for release in (False, True)}
    for target, release, samples in rows:
        if not fixture or target == "aarch64":
            continue
        if (target, release) not in missing or bool(samples) != (target == WASI):
            raise ValueError(f"{source} has an unexpected or unexercised {target} profile (release={release})")
        missing.remove((target, release))
    if missing:
        raise ValueError(f"{source} is missing WASI or AArch64 Linux profiles {sorted(missing)}")
    return rows


def check_server(command, cwd):
    # Use a fresh server and one connection to check independent account and region totals.
    requests = (
        (2, 3, 5, 200, totals(2, 3, 5, 5)),
        (2, 3, 1_000_001, 400, b"{}"),
        (2, 4, 17, 200, totals(2, 4, 22, 17)),
        (1, 3, 1, 200, totals(1, 3, 1, 6)),
    )
    with subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            with closing(connection(port_line(proc.stdout))) as conn:
                for account, region, units, code, expected in requests:
                    body = send(conn, usage(account, region, units), code)
                    if body != expected:
                        raise ValueError(f"HTTP expected {expected!r}, got {body!r}")
            if proc.poll() is not None:
                raise ValueError("HTTP server exited before shutdown")
        finally:
            proc.kill()
            out, err = proc.communicate(timeout=5)
            if out or err:
                raise ValueError(f"unexpected HTTP output {out!r} {err!r}")


def execute(binary, target, sample, wasmtime=None):
    cwd = sample.cwd or binary.parent
    if target == WASI:
        runner = (wasmtime, "run", "--dir=.") if sample.cwd else (wasmtime, "run")
    else:
        runner = direct_runner(target, ROOT)
    if runner is None:
        raise RuntimeError(f"no runner for {target}")
    command = [*runner, binary, *sample.args]
    if sample.server:
        return check_server(command, cwd)
    output = cwd / "output"
    if (file := sample.output) is not None:
        output.unlink(missing_ok=True)
        if file.initial is not None:
            output.write_bytes(file.initial)
        expected_files = {output, *cwd.iterdir()}
    result = subprocess.run(command, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    actual = result.returncode, result.stdout, result.stderr
    expected = sample.status, sample.stdout, sample.stderr
    if actual != expected:
        raise ValueError(f"{sample.args} expected {expected!r}, got {actual!r}")
    if file is not None:
        if output.read_bytes() != file.expected:
            raise ValueError(f"{sample.args} wrote unexpected bytes to {output.name}")
        if changed := set(cwd.iterdir()) ^ expected_files:
            raise ValueError(f"{sample.args} changed directory entries {sorted(p.name for p in changed)}")
    # The next target runs the same fixture and must start with a clean tree.
    if sample.sandbox is not None and os.path.lexists(sample.sandbox):
        raise ValueError(f"sample left files in {sample.sandbox}")


def selection(stderr):
    reports = [line for line in stderr.splitlines() if line.startswith(b"mir:")]
    if len(reports) != 1 or not (match := re.fullmatch(rb"mir: ([0-9]+) functions", reports[0])):
        raise ValueError(f"invalid MIR selection count: {stderr!r}")
    return int(match[1])


def kernel_data():
    # The raw kernel ends with a CRC-32 nibble table and two strings. Recover its code boundary
    # from those bytes, independently of the number of instructions claimed by the receipt.
    table = []
    for value in range(16):
        for _ in range(4):
            value = (value >> 1) ^ (0xedb88320 if value & 1 else 0)
        table.append(value)
    return struct.pack("<16I", *table) + b"qq-os: hello NS16550A rv32\r\ncrc=0x\x00123456789\x00"


def verify(qq, source, target, mir=False, *, output=None, samples=(), wasmtime=None, probe=None,
           release=True):
    with tempfile.TemporaryDirectory() as td:
        work = Path(td).resolve()
        checked = output if output is not None else work / "checked"
        plain = work / "plain"
        cmd = [qq, "build", *(["--release"] if release else []), "-t", target, source]
        if target == "riscv32-raw":
            cmd += ["--freestanding", "--stack-limit", "4096"]
        if mir:
            cmd.append("--mir")
        flags = ["--timings"] if mir else []
        result = subprocess.run([*cmd, *flags, "--verify-output", "--receipt", "-", "-o", checked],
                                cwd=ROOT, capture_output=True, timeout=30)
        if result.returncode:
            raise ValueError(f"build {cmd} failed: {result.stderr!r}")
        proof = json.loads(result.stdout, object_pairs_hook=unique_fields)
        member = "app.wasm" if target == "web" else ""
        check_receipt_schema(proof, checked / member, target, True)
        artifact = (checked / member).read_bytes()
        if target in NATIVE and not matches_target(artifact, target):
            raise ValueError(f"wrong executable format or CPU for {target}")
        if proof["release"] is not release:
            raise ValueError("receipt has the wrong build profile")
        if probe is not None:
            data = kernel_data() if target == "riscv32-raw" else b""
            replay_counts(probe, target, checked / member, proof, raw_data=data)
        # Straight-line Wasm can have zero branches. Replay checks the exact count against the module.
        if target not in ("wasm32", WASI, "web") and not proof["verified_branches"]:
            raise ValueError("native verifier reported no branches")
        # Exercise the normal command without timings, receipt or verification flags.
        subprocess.run([*cmd, "-o", plain], cwd=ROOT, timeout=30, check=True)
        if artifact != (plain / member).read_bytes():
            raise ValueError("--verify-output changed the artifact")
        for sample in samples:
            execute(checked, target, sample, wasmtime)
        return proof, selection(result.stderr) if mir else 0


def check_mir(qq, source, target, direct, *, output=None, samples=(), probe=None):
    proof, selected = verify(qq, source, target, mir=True, output=output, samples=samples, probe=probe,
                             release=direct["release"])
    if not selected and proof != direct:
        raise ValueError("MIR fallback changed the artifact or its verification receipt")
    if any(proof[key] != direct[key] for key in SOURCE_FACTS):
        raise ValueError("MIR selection changed source, bounds or reachability facts")
    # A selected body can have the same encoding. Require distinct output somewhere in each suite.
    return selected, proof["artifact_sha256"] != direct["artifact_sha256"]


def elf_text(path):
    image = path.read_bytes()
    offset, size = parse_elf64_text(image)
    if not size or offset + size > len(image):
        raise ValueError(f"invalid .text range in {path}")
    return image[offset:offset + size]


def x64_pair(qq, source, samples, probe, release):
    with tempfile.TemporaryDirectory() as td:
        work = Path(td).resolve()
        direct, mir = work / "direct", work / "mir"
        proof, _ = verify(qq, source, "x86_64-linux", output=direct, samples=samples, probe=probe, release=release)
        selected, changed = check_mir(qq, source, "x86_64-linux", proof, output=mir, samples=samples, probe=probe)
        # An ELF metadata change alone does not demonstrate different machine code.
        return proof, selected, changed and elf_text(direct) != elf_text(mir)


def check_profile_builds(qq, probe, work):
    for target in ("x86_64-linux", "aarch64-linux"):
        image = work / target
        info = profile_build.build(qq, ROOT / ATOMIC_SOURCE, image, target)
        profile_build.validate_receipt(info, target, ["-t", target, "--profile"])
        receipt = {key: info[key] for key in KEYS}
        check_receipt_schema(receipt, image, target, True)
        replay_counts(probe, target, image, receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    run = parser.add_mutually_exclusive_group()
    run.add_argument("--run-linux", action="store_true", help="execute verified Linux samples, including x64 MIR")
    run.add_argument("--run-wasi", metavar="WASMTIME", help="compare with AArch64 and run WASI samples")
    args = parser.parse_args()
    os.environ["QQ_STD"] = str(ROOT / "std")
    qq = args.qq.resolve()
    wasmtime = None
    if args.run_wasi is not None:
        if not (exe := shutil.which(args.run_wasi)):
            parser.error(f"missing Wasmtime executable {args.run_wasi!r}")
        wasmtime = Path(exe).resolve()
    live = (WASI,) if wasmtime else TARGETS if args.run_linux else ()
    remaining_app_dev = {(source, target) for source, _ in APPS if source.startswith("bench/")
                         for target in TARGETS} if args.run_linux else set()
    app_dev_count = len(remaining_app_dev)
    count = fallback = executed = runs = 0
    atomic_dev = wasi_dev = 0
    changed = {True: set(), False: set()}
    dev_sources = set()
    exercised = set()
    with tempfile.TemporaryDirectory() as td:
        direct = direct_runner("x86_64-linux", ROOT) == ()
        work = Path(td).resolve()
        probe = build_probe(qq, ROOT, work, os.environ, direct=direct)
        if args.run_linux:
            check_profile_builds(qq, probe, work)
        for kind, source, targets, fixture in programs(work):
            if wasmtime and WASI not in targets:
                continue
            if args.run_linux:
                # Move Mach-O checks for WASI programs to the pinned Wasmtime job.
                if WASI in targets:
                    targets = tuple(target for target in targets if target not in ("aarch64", WASI))
            if live and kind != "example" and (not fixture or not set(live).issubset(targets)):
                raise ValueError(f"incomplete runtime coverage for {source}")
            references = {}
            dev_targets = TARGETS if args.run_linux and kind == "app" else ()
            rows = (wasi_configurations(source, fixture) if wasmtime else
                    configurations(source, targets, fixture, live, dev_targets=dev_targets))
            for target, release, samples in rows:
                try:
                    if target == "x86_64-linux":
                        proof, selected, different = x64_pair(qq, source, samples, probe, release)
                        binaries = 2
                        if different:
                            changed[release].add(kind)
                        if not release:
                            dev_sources.add(source)
                        elif not selected:
                            fallback += 1
                    else:
                        proof, _ = verify(qq, source, target, samples=samples, wasmtime=wasmtime,
                                          probe=probe, release=release)
                        binaries = 1
                        if not release and source == ATOMIC_SOURCE and target in AARCH64_TARGETS:
                            atomic_dev += 1
                    if source == MIXED_SOURCE and not proof["bounds_retained"]:
                        raise ValueError("missing bounds check on the overflow argument")
                    references[release] = source_facts(proof, references.get(release), source, target)
                    if release:
                        count += binaries
                    if dev_targets and not release:
                        if not samples or (source, target) not in remaining_app_dev:
                            raise ValueError(f"{source} {target} unexpected, repeated or unexercised dev app row")
                        remaining_app_dev.remove((source, target))
                    if samples:
                        exercised.add((kind, target))
                        executed += binaries
                        runs += binaries * len(samples)
                        if target == WASI and not release:
                            wasi_dev += binaries
                except (AssertionError, OSError, ValueError, struct.error, subprocess.SubprocessError) as exc:
                    profile = "release" if release else "dev"
                    raise RuntimeError(f"{source} {target} {profile} verification failed") from exc
    if not wasmtime:
        if missing := DEV_MIR - dev_sources:
            raise ValueError(f"missing dev MIR pairs: {sorted(map(str, missing))}")
        for release, kinds in changed.items():
            if missing := {"app", "std"} - kinds:
                profile = "release" if release else "dev"
                raise ValueError(f"no distinct {profile} MIR machine code for {sorted(missing)}")
        print(f"PASS {len(dev_sources)} x86-64 dev pairs match ordinary builds and verifier counts")
    if live:
        missing = {(kind, target) for kind in ("app", "std", "abi") for target in live} - exercised
        if missing:
            raise ValueError(f"missing executions: {sorted(missing)}")
        print(f"PASS {runs} executions of {executed} verified binaries produced the expected output")
    if wasmtime:
        print(f"PASS {wasi_dev} WASI development artifacts match ordinary builds and verifier counts")
    if remaining_app_dev:
        raise ValueError(f"missing dev app executions: {sorted(remaining_app_dev)}")
    if app_dev_count:
        print(f"PASS {app_dev_count} dev app and target pairs match ordinary builds and verifier counts")
    expected_atomic_dev = 1 if args.run_linux else 2
    if atomic_dev != expected_atomic_dev:
        raise ValueError(f"expected {expected_atomic_dev} AArch64 dev atomic builds, ran {atomic_dev}")
    print(f"PASS {atomic_dev} AArch64 dev atomic artifacts match ordinary builds and verifier counts")
    detail = "" if wasmtime else f" including {fallback} MIR fallbacks"
    print(f"PASS {count} release artifacts match ordinary builds and verifier counts{detail}")


if __name__ == "__main__":
    main()
