#!/usr/bin/env python3
"""Exercise one release program through both interpreters, both C11 compilers, direct targets and MIR."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from direct_host import direct_runner
from direct_linux import TARGETS
from test_verify_programs import check_mir, source_facts, verify

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "bench/backend_parity.qq"
# The oracle is independent of the interpreter. A shared cleanup bug can affect every path.
# Owners record their tags on construction and close. The trace starts with outer (5), temporary (3),
# index (2) and temporary close (3). Success (1) precedes defer (4) and outer close (5). Recovery (6) follows.
FLOATS = b"9223372036854775808\n18446744073709551615\n0\n"
# The second index is 2^32. Close the temporary before recording the lazy fallback (8).
# On the first run the callback returns none at 5, so the capture never records 7.
SUCCESS = b"16777216\n9223372036854775808\n11\n313\n99\n35\n"
RECOVERED = b"16777220\n9223373136366403584\n8\n3238\n12\n57\n"
CASES = (
    ("success", b"28\n5323145\n459\n126\n-9223372036854775808\n0\n0\n-4\n" + FLOATS + SUCCESS, None),
    ("early return", b"31\n5323456\n388\n165\n4611686018427387904\n0\n1\n-2\n" + FLOATS + RECOVERED, None),
    ("assert", b"", 1),
    ("index", b"", 5),
    ("division", b"", 16),
    ("reversed slice", b"", 5),
    ("remainder", b"", 16),
    ("explicit trap", b"", 4),
    ("helper division", b"", 16),
    ("index before division", b"", 5),
    ("uncaught error", b"532345\n", "missing"),
    ("first of two invalid indices", b"", 5),
    ("second index before division", b"", 5),
)


def commands(stage0, selfhost, wasmtime, tmp):
    for label, compiler in (("stage0-interp", stage0), ("interp", selfhost)):
        yield label, [compiler, "run", "--release", "-t", "interp", SOURCE, "--"]
    for label, compiler in (("stage0-c11", stage0), ("selfhost-c11", selfhost)):
        c_file, binary = tmp / f"{label}.c", tmp / label
        subprocess.run([compiler, "build", "--release", "-t", "c11", "-o", c_file, SOURCE],
                       cwd=ROOT, timeout=30, check=True)
        subprocess.run([shutil.which("clang") or "cc", "-std=c11", "-O2", c_file, "-lm", "-pthread", "-o", binary],
                       cwd=ROOT, timeout=30, check=True)
        yield label, [binary]

    reference = None
    for target in (*TARGETS, "wasm32-wasi"):
        runner = (wasmtime, "run") if target == "wasm32-wasi" else direct_runner(target, ROOT)
        if runner is None:
            raise RuntimeError(f"no runner for {target}")
        binary = tmp / target
        proof, _ = verify(selfhost, SOURCE, target, output=binary)
        reference = source_facts(proof, reference, SOURCE, target)
        yield target, [*runner, binary]
        if target == "x86_64-linux":
            mir = tmp / f"{target}-mir"
            selected, changed = check_mir(selfhost, SOURCE, target, proof, output=mir)
            # Keep a witness that the second run exercises different code.
            if not selected or not changed:
                raise ValueError("parity program did not exercise distinct MIR code")
            yield mir.name, [*runner, mir]


def diagnostics(target, argc, code, lines):
    if code is None:
        return b""

    if code == "missing":
        if target in ("stage0-interp", "interp"):
            compiler = "qqc" if target == "stage0-interp" else "qq"
            return f"{compiler} [interp]: returned error 'missing' (0xb6f40207)\n".encode()
        return b"qq error: missing\n"
    if target == "stage0-interp":
        return f"qqc [interp]: trapped with code 0x{code:02x}\n".encode()

    def line(prefix):
        return next(i for i, text in enumerate(lines, 1) if text.startswith(prefix))

    if argc in (12, 13):
        name, caller = "pair", line(" if n>=12:")
        site = line(" first=s[" if argc == 12 else " second=s[")
    elif argc in (9, 10):
        name, caller, site = "mix", line(" if n>=9:"), line("mix(")
    else:
        name = None
        caller = site = line(f" if n=={argc}:")
    reason = {1: "assert", 4: "trap", 5: "bounds", 16: "div0"}[code]
    if target == "interp":
        loc = f"{SOURCE}:{site}"
        helper = f"  in {name} ({loc})\n" if name else ""
        return f"qq trap {code} ({reason}) at {loc}\n{helper}  in main ({SOURCE}:{caller})\n".encode()
    if target == "wasm32-wasi":
        return f"qq trap 0x{code:08x}\n".encode()
    if target == "stage0-c11":
        return f"qq trap 0x{code:x}\n".encode()
    return f"qq trap 0x{code:02x} ({reason}) at {Path(SOURCE).name}:{site}\n".encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--wasmtime", default="wasmtime")
    args = parser.parse_args()
    if not __debug__:
        parser.error("receipt checks require Python assertions")
    if args.stage0.samefile(args.selfhost):
        parser.error("pass distinct Stage 0 and Selfhost compilers")
    os.environ["QQ_STD"] = str(ROOT / "std")
    lines = (ROOT / SOURCE).read_text(encoding="utf-8").splitlines()
    failures = runs = 0
    with tempfile.TemporaryDirectory() as name:
        for target, command in commands(args.stage0.resolve(), args.selfhost.resolve(), args.wasmtime, Path(name)):
            for count, (label, output, error) in enumerate(CASES):
                result = subprocess.run([*command, *(["x"] * count)], cwd=ROOT, capture_output=True, timeout=15)
                actual = result.returncode, result.stdout, result.stderr
                expected = (47 if error is None else 1, output, diagnostics(target, count + 1, error, lines))
                runs += 1
                if actual != expected:
                    failures += 1
                    print(f"FAIL {target} {label} (argc={count + 1}) expected {expected!r}, got {actual!r}",
                          file=sys.stderr)
    print(f"{runs - failures}/{runs} backend parity checks passed")
    return int(failures != 0)


if __name__ == "__main__":
    sys.exit(main())
