#!/usr/bin/env python3
"""Compare flexgrep and ripgrep on the same generated literal-search corpus."""

from __future__ import annotations

import argparse
import pathlib
import shutil
import statistics
import subprocess
import tempfile
import time


MAX_FILE_BYTES = 16 * 1024 * 1024
MIN_COMPARISON_ROUNDS = 9


def run(command: list[str], cwd: pathlib.Path) -> tuple[int, str]:
    start = time.perf_counter_ns()
    proc = subprocess.run(command, cwd=cwd, text=True, capture_output=True)
    elapsed = time.perf_counter_ns() - start
    if proc.returncode != 0:
        raise RuntimeError(f"{command[0]} failed ({proc.returncode}): {proc.stderr}")
    return elapsed, proc.stdout


def relative_rows(output: str) -> list[str]:
    return sorted(row.removeprefix("corpus/") for row in output.splitlines())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=pathlib.Path, default=pathlib.Path("target/flexgrep"))
    parser.add_argument("--runs", type=int, default=12,
                        help=f"number of interleaved rounds, at least {MIN_COMPARISON_ROUNDS} for a comparison")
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
        file_count = 64
        lines_per_file = 4096
        expected_counts, expected_regex, expected_files = [], [], []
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
            (corpus / filename).write_text("".join(rows), encoding="utf-8")
            expected_counts.append(f"{filename}:{hits}")
            if hits:
                expected_files.append(filename)
        expected_counts.sort()
        expected_regex.sort()
        expected_files.sort()
        (root / ".ignore").write_text("part-00.txt\n", encoding="ascii")
        (corpus / "binary.bin").write_bytes(b"needle\x00not text\n")
        with (corpus / "oversized.txt").open("wb") as file:
            file.write(b"needle\n")
            file.truncate(MAX_FILE_BYTES + 1)

        qq_base = [str(binary), "--max-bytes", str(MAX_FILE_BYTES)]
        rg_base = [rg, "--no-config", "--no-ignore", "--hidden", "--no-unicode", "-j1",
                   "--max-filesize", str(MAX_FILE_BYTES), "--no-heading", "--color", "never"]
        qq = [*qq_base, "--count", "needle", "corpus"]
        ref = [*rg_base, "--count", "--include-zero", "--fixed-strings", "needle", "corpus"]
        _, qq_out = run(qq, root)
        _, rg_out = run(ref, root)
        if relative_rows(qq_out) != expected_counts or relative_rows(rg_out) != expected_counts:
            raise SystemExit(
                "FAIL: flexgrep or ripgrep counts differ from the generated corpus\n"
                f"flexgrep:\n{qq_out}ripgrep:\n{rg_out}"
            )

        pattern = "token=needl[eo]"
        qq_regex = run([*qq_base, "--regex", pattern, "corpus"], root)[1]
        rg_regex = run([*rg_base, "--line-number", "--column", pattern, "corpus"], root)[1]
        if relative_rows(qq_regex) != expected_regex or relative_rows(rg_regex) != expected_regex:
            raise SystemExit("FAIL: flexgrep or ripgrep regex records differ from the generated corpus")

        qq_files = run([*qq_base, "--files-with-matches", "needle", "corpus"], root)[1]
        rg_files = run([*rg_base, "--files-with-matches", "--fixed-strings", "needle", "corpus"], root)[1]
        if relative_rows(qq_files) != expected_files or relative_rows(rg_files) != expected_files:
            raise SystemExit("FAIL: flexgrep or ripgrep matching paths differ from the generated corpus")

        qq_times: list[float] = []
        rg_times: list[float] = []
        for run_index in range(args.runs):
            pair = ((qq, ref) if run_index % 2 == 0 else (ref, qq))
            for command in pair:
                elapsed, output = run(command, root)
                if relative_rows(output) != expected_counts:
                    raise RuntimeError(f"{command[0]} count output changed on round {run_index + 1}")
                (qq_times if command is qq else rg_times).append(elapsed / 1e6)
        print(f"PASS literal counts, regex records and matching paths for {file_count * lines_per_file} text lines "
              "with one binary and one oversized file skipped")
        if args.runs < MIN_COMPARISON_ROUNDS:
            print(f"Smoke check passed. Use at least {MIN_COMPARISON_ROUNDS} rounds for a comparison.")
            return 0
        qq_med = statistics.median(qq_times)
        rg_med = statistics.median(rg_times)
        print(f"flexgrep median {qq_med:.3f} ms across {args.runs} runs")
        print(f"ripgrep median {rg_med:.3f} ms across {args.runs} runs")
        print(f"ratio flexgrep/ripgrep {qq_med / rg_med:.2f}x")
        print("Single worker and ASCII literal search. Includes hidden and ignored paths and zero counts.")
        print("Includes process startup, filesystem cache is warm, and compilation is excluded")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
