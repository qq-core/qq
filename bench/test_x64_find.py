#!/usr/bin/env python3
"""Compare string search edge cases on Stage 0 and verified direct x86-64."""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STAGE0 = ROOT / "target" / "release" / "qqc"
NEEDLE = "b123456789abcdef"


def fixture() -> tuple[str, list[str]]:
    cases = []
    for length in range(97):
        cases.append("a" * length)
        if length >= len(NEEDLE):
            cases.append("a" * (length - len(NEEDLE)) + NEEDLE)
    for pos in range(81):
        cases.append("a" * pos + NEEDLE + "a" * (80 - pos))
    cases.append("a" * 31 + NEEDLE + "a" * 16 + NEEDLE)
    # Match the first and last byte exactly, then force the next probe to change.
    false_pair = NEEDLE[0] + "x" * (len(NEEDLE) - 2) + NEEDLE[-1]
    for pos in (0, 8, 23, 24, 26, 39, 40):
        cases.append("a" * pos + false_pair + "a" * 24 + NEEDLE + "a" * 8)
    pairs = [(hay, NEEDLE) for hay in cases]
    pairs.extend((
        ("", ""), ("abc", ""), ("", "a"), ("a", "a"), ("a" * 512, "z"),
        ("ø雪" * 31 + "水火" + "ø雪", "水火"),
        ("ab" * 180 + "ac", "ab" * 31 + "ac"),
        ("ab" * 180, "ab" * 31 + "ac"),
    ))
    lines = [
        "import std/io",
        "import std/str",
        "probe(hay, needle str) uses io alloc:",
        ' if str.find(hay, needle) as i: io.println(f"{i}")',
        ' else: io.println("-1")',
        "main() uses io alloc:",
    ]
    for hay, needle in pairs:
        args = ", ".join(json.dumps(value, ensure_ascii=False) for value in (hay, needle))
        lines.append(f" probe({args})")
    expected = [str(hay.encode().find(needle.encode())) for hay, needle in pairs]
    return "\n".join(lines) + "\n", expected


def run(cmd: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=180)
    if result.returncode:
        raise RuntimeError(
            f"command failed ({result.returncode}): {' '.join(cmd)}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result


def build_and_check(compiler: Path, exe: Path, source: Path, expected: list[str],
                    env: dict[str, str], *flags: str) -> None:
    run([str(compiler), "build", "--release", *flags, "-o", str(exe), str(source)], env)
    actual = run([str(exe)], env).stdout.splitlines()
    if len(actual) != len(expected):
        raise AssertionError(f"{exe.name}: got {len(actual)} results, expected {len(expected)}")
    for case, (got, want) in enumerate(zip(actual, expected), 1):
        if got != want:
            raise AssertionError(f"{exe.name} case {case}: got {got}, expected {want}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage0", type=Path, default=STAGE0)
    parser.add_argument("--candidate-compiler", type=Path)
    args = parser.parse_args()
    stage0 = args.stage0.resolve()
    if not stage0.is_file():
        raise SystemExit(f"Stage 0 compiler not found: {stage0}")
    env = dict(os.environ, QQ_STD=str(ROOT / "std"))

    with tempfile.TemporaryDirectory(prefix="qq-x64-find-") as temp:
        td = Path(temp)
        source = td / "find_boundaries.qq"
        fixture_text, expected = fixture()
        source.write_text(fixture_text, encoding="utf-8")
        if args.candidate_compiler is None:
            candidate = td / "qq-candidate"
            run([str(stage0), "build", "--release", "-t", "x86_64-linux",
                 "--verify-output", "-o", str(candidate), str(ROOT / "selfhost/src/main.qq")], env)
        else:
            candidate = args.candidate_compiler.resolve()
            if not candidate.is_file():
                raise SystemExit(f"Candidate compiler not found: {candidate}")

        # Stage 0 native builds compile its C11 output to an executable.
        build_and_check(stage0, td / "stage0-fixture", source, expected, env, "-t", "native")
        build_and_check(candidate, td / "candidate-fixture", source, expected, env,
                        "-t", "x86_64-linux", "--verify-output")
        print(f"PASS Stage 0 C11 and verified x86-64: {len(expected)} string search cases")


if __name__ == "__main__":
    main()
