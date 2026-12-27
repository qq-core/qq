#!/usr/bin/env python3
"""Verify direct release artifacts for whole programs and standard library workloads."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from stdlib_cases.core_data_gfx_ui import cases_core_data_gfx_ui
from stdlib_cases.serde_containers import cases_serde_containers
from verify_output import check_receipt_schema

ROOT = Path(__file__).resolve().parents[1]
PORTABLE = ("x86_64-linux", "aarch64-linux", "riscv64-linux", "wasm32")
HOSTED = (*PORTABLE, "x86_64-windows", "aarch64", "wasm32-wasi")
SOURCE_FACTS = ("source_sha256", "bounds_proved", "bounds_retained", "reachable_trust_count", "reachable_extern_count")

# Exercise every app on x86-64 Linux and spread the remaining builds over formats supporting the required operations.
APPS = (
    ("bench/apps/reports/reports.qq", HOSTED),
    ("examples/kernel_rv32.qq", ("riscv32-raw",)),
    ("examples/web_ui.qq", ("web",)),
    ("bench/apps/data/data.qq", ("wasm32-wasi",)),
    ("bench/apps/gzip/main.qq", ("x86_64-windows",)),
    ("bench/apps/hash/hash.qq", ("aarch64-linux",)),
    ("bench/apps/http/http.qq", ("riscv64-linux",)),
    ("bench/apps/rg/search.qq", ("x86_64-linux",)),
    ("bench/apps/stacks/stacks.qq", ("aarch64",)),
    ("bench/apps/terrain/terrain.qq", ("wasm32",)),
    ("bench/links/links.qq", ("x86_64-linux",)),
)


def programs(tmp):
    for source, targets in APPS:
        kind = "app" if source.startswith("bench/") else "example"
        if kind == "app" and "x86_64-linux" not in targets:
            targets = (*targets, "x86_64-linux")
        yield kind, source, targets
    for suite in (cases_serde_containers, cases_core_data_gfx_ui):
        cases = suite()
        if not cases:
            raise ValueError(f"empty standard library suite {suite.__name__}")
        for case in cases:
            source = tmp / f"{case.name}.qq"
            source.write_text(case.source(tmp), encoding="utf-8")
            yield "std", source, PORTABLE


def selection(stderr):
    reports = [line for line in stderr.splitlines() if line.startswith(b"mir:")]
    if len(reports) != 1 or not (match := re.fullmatch(rb"mir: ([0-9]+) functions", reports[0])):
        raise ValueError(f"invalid MIR selection count: {stderr!r}")
    return int(match[1])


def verify(qq, source, target, mir=False, *, output=None):
    with tempfile.TemporaryDirectory() as td:
        checked = output if output is not None else Path(td) / "checked"
        plain = Path(td) / "plain"
        cmd = [qq, "build", "--release", "-t", target, source]
        if target == "riscv32-raw":
            cmd += ["--freestanding", "--stack-limit", "4096"]
        if mir:
            cmd.append("--mir")
        flags = ["--timings"] if mir else []
        result = subprocess.run([*cmd, *flags, "--verify-output", "--receipt", "-", "-o", checked],
                                cwd=ROOT, capture_output=True, timeout=30)
        if result.returncode:
            raise ValueError(f"build {cmd} failed: {result.stderr!r}")
        proof = json.loads(result.stdout)
        member = "app.wasm" if target == "web" else ""
        check_receipt_schema(proof, checked / member, target, True)
        if proof["release"] is not True:
            raise ValueError("expected release build")
        for key, value in proof.items():
            if key.startswith(("verified_", "bounds_", "reachable_")) and (type(value) is not int or value < 0):
                raise ValueError(f"invalid {key} count {value!r}")
        # Wasm verification is structural and reports body bytes.
        if target not in ("wasm32", "wasm32-wasi", "web") and not proof["verified_branches"]:
            raise ValueError("native verifier reported no branches")
        # Exercise the normal command without timings, receipt or verification flags.
        subprocess.run([*cmd, "-o", plain], cwd=ROOT, timeout=30, check=True)
        if (checked / member).read_bytes() != (plain / member).read_bytes():
            raise ValueError("--verify-output changed the release artifact")
        return proof, selection(result.stderr) if mir else 0


def check_mir(qq, source, target, direct, *, output=None):
    proof, selected = verify(qq, source, target, mir=True, output=output)
    if not selected and proof != direct:
        raise ValueError("MIR fallback changed the release artifact or its verification receipt")
    if any(proof[key] != direct[key] for key in SOURCE_FACTS):
        raise ValueError("MIR selection changed source, bounds or reachability facts")
    # A selected body can have the same encoding. Require distinct output somewhere in each suite.
    return selected, proof["artifact_sha256"] != direct["artifact_sha256"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not __debug__:
        parser.error("receipt checks require Python assertions")
    os.environ["QQ_STD"] = str(ROOT / "std")
    qq = args.qq.resolve()
    count = fallback = 0
    changed = set()
    with tempfile.TemporaryDirectory() as td:
        for kind, source, targets in programs(Path(td)):
            reference = None
            for target in targets:
                try:
                    proof, _ = verify(qq, source, target)
                    facts = {key: proof[key] for key in SOURCE_FACTS}
                    if target == "x86_64-linux":
                        selected, different = check_mir(qq, source, target, proof)
                        count += 1
                        if different:
                            changed.add(kind)
                        elif not selected:
                            fallback += 1
                except (AssertionError, OSError, ValueError, subprocess.SubprocessError) as exc:
                    raise RuntimeError(f"{source} {target} verification failed") from exc
                if reference is None:
                    reference = facts
                elif facts != reference:
                    raise ValueError(f"{source} {target} receipt differs from {targets[0]}: {facts} vs {reference}")
                count += 1
    if changed != {"app", "std"}:
        raise ValueError(f"incomplete MIR coverage: changed {sorted(changed)}, fallback {fallback}")
    print(f"PASS {count} verified release artifacts match ordinary builds including {fallback} MIR fallbacks")


if __name__ == "__main__":
    main()
