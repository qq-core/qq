#!/usr/bin/env python3
"""Compare flexgrep and ripgrep on the same generated literal-search corpus."""

from __future__ import annotations

import argparse
import math
import pathlib
import shutil
import statistics
import subprocess
import sys
import tempfile
import time


MAX_FILE_BYTES = 16 * 1024 * 1024
MIN_COMPARISON_ROUNDS = 10
COMPARISON_HELP = f"Use an even number of rounds, at least {MIN_COMPARISON_ROUNDS}, for a comparison."


def paired_ratio(flexgrep, ripgrep):
    """Return the median elapsed time ratio on a log scale for complete alternating pairs.

    >>> paired_ratio([20, 10] * 5, [10, 20] * 5)
    1.0
    >>> paired_ratio([20, 10] * 5 + [20], [10, 20] * 5 + [10]) is None
    True
    >>> round(paired_ratio([1, 2, 100] * 4, [1, 100, 101] * 4), 2)
    0.99
    """
    rounds = len(flexgrep)
    if rounds < MIN_COMPARISON_ROUNDS or rounds % 2 or rounds != len(ripgrep):
        return None
    # The geometric midpoint of the two central ratios treats reciprocal order effects symmetrically.
    ratios = sorted(q / r for q, r in zip(flexgrep, ripgrep))
    middle = rounds // 2
    return math.sqrt(ratios[middle - 1] * ratios[middle])


def check(result: subprocess.CompletedProcess, expected: tuple[bytes, bytes]) -> None:
    if result.returncode:
        raise RuntimeError(f"{result.args[0]} failed ({result.returncode}): {result.stderr[:240]!r}")
    stdout, stderr = expected
    if result.stderr != stderr:
        raise RuntimeError(f"{result.args[0]} unexpected diagnostics: {result.stderr[:240]!r}")
    if result.stdout != stdout:
        raise RuntimeError(f"{result.args[0]} returned different records for {result.args[1:]}")


def check_arguments(binary: pathlib.Path, root: pathlib.Path) -> None:
    (root / "-i").write_bytes(b"prefix --help\n")
    result = subprocess.run([binary, "--", "--help", "-i"], cwd=root, capture_output=True)
    check(result, (b"-i:1:8:prefix --help\n",
                   b"flexgrep: files=1 matches=1 skipped_binary=0 skipped_large=0 errors=0\n"))
    result = subprocess.run([binary, "", "corpus"], cwd=root, capture_output=True)
    if (result.returncode, result.stdout, result.stderr) != (2, b"", b"flexgrep: PATTERN is required\n"):
        raise RuntimeError("an empty pattern must be rejected before searching any paths")


def check_redirect(binary: pathlib.Path, root: pathlib.Path) -> None:
    if sys.platform not in ("linux", "darwin"):
        return
    folder = root / "redirect"
    folder.mkdir()
    line = b"needle" + b"x" * 65536
    (folder / "a").write_bytes(line + b"\n")
    command = [binary, "needle", folder.name]
    target = folder / "z"
    with target.open("wb") as output:
        result = subprocess.run(command, cwd=root, stdout=output, stderr=subprocess.PIPE)
    if (result.returncode, target.read_bytes(), result.stderr) != (
            0, b"a:1:1:" + line + b"\n", b"flexgrep: files=1 matches=1 skipped_binary=0 skipped_large=0 errors=0\n"):
        raise RuntimeError("flexgrep counted its own output or changed a long record")
    full = pathlib.Path("/dev/full")
    if full.is_char_device():
        with full.open("wb") as output:
            result = subprocess.run(command, cwd=root, stdout=output, stderr=subprocess.PIPE)
        if result.returncode != 1 or result.stderr != b"flexgrep: cannot write output\n":
            raise RuntimeError("flexgrep missed a failed write")


def memory(cwd, commands, expected):
    bench = pathlib.Path(__file__).resolve().parent.parent.parent / "bench"
    if sys.platform != "linux" or sys.version_info < (3, 11) or not (bench / "apps/flagship.py").is_file():
        return ["unavailable"] * len(commands)
    sys.path.insert(0, str(bench))
    from apps.flagship import vmhwm

    peaks = []
    for command, outputs in zip(commands, expected):
        result, peak = vmhwm(command, cwd=cwd)
        check(result, outputs)
        peaks.append(f"{peak} KiB" if peak is not None else "unobserved")
    return peaks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=pathlib.Path, default=pathlib.Path("target/flexgrep"))
    parser.add_argument("--runs", type=int, default=12,
                        help=f"Number of alternating rounds (default %(default)s). {COMPARISON_HELP}")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    binary = args.binary.resolve()
    rg = shutil.which("rg")
    if not binary.is_file() or not rg:
        parser.error("build target/flexgrep and install ripgrep first")
    rg = str(pathlib.Path(rg).resolve())

    with tempfile.TemporaryDirectory(prefix="qq-flexgrep-bench-") as temp:
        root = pathlib.Path(temp)
        corpus = root / "corpus"
        corpus.mkdir()
        check_arguments(binary, root)
        check_redirect(binary, root)
        file_count = 64
        lines_per_file = 4096
        expected_counts, expected_regex, expected_files = [], [], []
        total_hits = 0
        for file_index in range(file_count):
            prefix = "." if file_index == 1 else ""
            filename = f"{prefix}part-{file_index:02d}.txt"
            rows = []
            hits = 0
            for line_index in range(lines_per_file):
                bucket = (line_index + file_index * 13) % 17 if file_index < file_count - 1 else 2
                marker = ("needle", "needlo")[bucket] if bucket < 2 else "ordinary"
                leading = f"file={file_index:02d} line={line_index:04d} "
                line = f"{leading}token={marker} payload=abcdefghij"
                rows.append(line + "\n")
                hits += bucket == 0
                if bucket < 2:
                    expected_regex.append(f"{filename}:{line_index + 1}:{len(leading) + 1}:{line}")
            (corpus / filename).write_bytes("".join(rows).encode("ascii"))
            total_hits += hits
            expected_counts.append(f"{filename}:{hits}")
            if hits:
                expected_files.append(filename)
        expected_counts.sort()
        expected_files.sort()
        # Sort paths while keeping each file's records in numeric line order.
        expected_regex.sort(key=lambda row: row.partition(":")[0])
        (root / ".ignore").write_text("part-00.txt\n", encoding="ascii")
        (corpus / "binary.bin").write_bytes(b"needle\x00not text\n")
        with (corpus / "oversized.txt").open("wb") as file:
            file.write(b"needle\n")
            file.truncate(MAX_FILE_BYTES + 1)

        def outputs(rows, matches):
            # The example reports paths relative to the root. rg includes the root in each path.
            summary = (f"flexgrep: files={file_count} matches={matches} "
                       "skipped_binary=1 skipped_large=1 errors=0\n")
            stdout = "".join(row + "\n" for row in rows).encode("ascii")
            reference = "".join("corpus/" + row + "\n" for row in rows).encode("ascii")
            return (stdout, summary.encode("ascii")), (reference, b"")

        qq_base = [str(binary), "--max-bytes", str(MAX_FILE_BYTES)]
        rg_base = [rg, "--no-config", "--no-ignore", "--hidden", "--no-unicode", "-j1",
                   "--max-filesize", str(MAX_FILE_BYTES), "--no-heading", "--color", "never",
                   "--sort", "path", "--path-separator", "/"]
        counts = ([*qq_base, "--count", "needle", "corpus"],
                  [*rg_base, "--count", "--include-zero", "--fixed-strings", "needle", "corpus"])
        pattern = "token=needl[eo]"
        regex = ([*qq_base, "--regex", pattern, "corpus"],
                 [*rg_base, "--line-number", "--column", pattern, "corpus"])
        paths_only = ([*qq_base, "--files-with-matches", "needle", "corpus"],
                      [*rg_base, "--files-with-matches", "--fixed-strings", "needle", "corpus"])
        wanted = outputs(expected_counts, total_hits)
        for pair, expected in ((counts, wanted), (regex, outputs(expected_regex, len(expected_regex))),
                               (paths_only, outputs(expected_files, total_hits))):
            for command, output in zip(pair, expected):
                check(subprocess.run(command, cwd=root, capture_output=True), output)

        times = ([], [])
        for i in range(args.runs):
            for arm in ((0, 1) if i % 2 == 0 else (1, 0)):
                command = counts[arm]
                start = time.perf_counter_ns()
                proc = subprocess.run(command, cwd=root, capture_output=True)
                elapsed = time.perf_counter_ns() - start
                check(proc, wanted[arm])
                times[arm].append(elapsed / 1e6)
        print(f"PASS literal counts, regex records and matching paths for {file_count * lines_per_file} text lines "
              "with one binary and one oversized file skipped")
        ratio = paired_ratio(*times)
        if ratio is None:
            print(f"Smoke check passed. {COMPARISON_HELP}")
            return 0
        peaks = memory(root, counts, wanted)
        for name, median, peak in zip(("flexgrep", "ripgrep"), map(statistics.median, times), peaks):
            print(f"{name} median {median:.3f} ms across {args.runs} runs, separate VmHWM {peak}")
        print(f"flexgrep/ripgrep elapsed time ratio {ratio:.3g}x (paired by round, median on a log scale)")
        print("Single worker and ASCII literal search. Includes hidden and ignored paths and zero counts.")
        print("Includes process startup, filesystem cache is warm, and compilation is excluded")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
