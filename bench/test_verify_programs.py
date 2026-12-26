#!/usr/bin/env python3
"""Verify direct release artifacts for whole programs and standard library workloads."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from stdlib_cases.core_data_gfx_ui import cases_core_data_gfx_ui
from stdlib_cases.serde_containers import cases_serde_containers
from verify_output import check_receipt_schema

ROOT = Path(__file__).resolve().parents[1]
PORTABLE = ("x86_64-linux", "aarch64-linux", "riscv64-linux", "wasm32")
HOSTED = (*PORTABLE, "x86_64-windows", "aarch64", "wasm32-wasi")
SOURCE_FACTS = ("source_sha256", "bounds_proved", "bounds_retained", "reachable_trust_count", "reachable_extern_count")

# Exercise every direct format and spread larger apps over targets supporting their file, thread and socket operations.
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
    yield from APPS
    for suite in (cases_serde_containers, cases_core_data_gfx_ui):
        cases = suite()
        if not cases:
            raise ValueError(f"empty standard library suite {suite.__name__}")
        for case in cases:
            source = tmp / f"{case.name}.qq"
            source.write_text(case.source(tmp), encoding="utf-8")
            yield source, PORTABLE


def verify(qq, source, target):
    with tempfile.TemporaryDirectory() as td:
        checked = Path(td) / "checked"
        plain = Path(td) / "plain"
        cmd = [qq, "build", "--release", "-t", target, source]
        if target == "riscv32-raw":
            cmd += ["--freestanding", "--stack-limit", "4096"]
        result = subprocess.run([*cmd, "--verify-output", "--receipt", "-", "-o", checked],
                                cwd=ROOT, stdout=subprocess.PIPE, timeout=30, check=True)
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
        # Plain builds may dispatch separately. Compare the exact code users get without either flag.
        subprocess.run([*cmd, "-o", plain], cwd=ROOT, timeout=30, check=True)
        if (checked / member).read_bytes() != (plain / member).read_bytes():
            raise ValueError("--verify-output changed the release artifact")
        return {key: proof[key] for key in SOURCE_FACTS}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not __debug__:
        parser.error("receipt checks require Python assertions")
    os.environ["QQ_STD"] = str(ROOT / "std")
    qq = args.qq.resolve()
    count = 0
    with tempfile.TemporaryDirectory() as td:
        for source, targets in programs(Path(td)):
            reference = None
            for target in targets:
                try:
                    facts = verify(qq, source, target)
                except (AssertionError, OSError, ValueError, subprocess.SubprocessError) as exc:
                    raise RuntimeError(f"{source} {target} verification failed") from exc
                if reference is None:
                    reference = facts
                elif facts != reference:
                    raise ValueError(f"{source} {target} receipt differs from {targets[0]}: {facts} vs {reference}")
                count += 1
    print(f"PASS {count} verified release artifacts match ordinary builds for apps and standard library cases")


if __name__ == "__main__":
    main()
