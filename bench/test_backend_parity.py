#!/usr/bin/env python3
"""Exercise one release program through both interpreters, both C11 compilers, direct targets and MIR."""

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from direct_host import direct_runner, unique_fields
from direct_linux import TARGETS
from scfg_cutover_report import check_report, function_coverage, global_coverage
from test_verify_programs import check_mir, source_facts, verify
from verify_receipts import build_probe
from wasm_parity import function_count, hosted

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "bench/backend_parity.qq"
# Match both production C linkers even on hosts with fused multiply-add.
C11_FLAGS = ("-std=c11", "-O2", "-fno-strict-aliasing", "-ffp-contract=off")
# The oracle is independent of the interpreter. A shared cleanup bug can affect every path.
# Owners record their tags on construction and close. The trace starts with outer (5), temporary (3),
# index (2) and temporary close (3). Success (1) precedes defer (4) and outer close (5). Recovery (6) follows.
FLOATS = b"9223372036854775808\n18446744073709551615\n0\n"
# The second index is 2^32. Close the temporary before recording the lazy fallback (8).
# On the first run the callback returns none at 5, so the capture never records 7.
SUCCESS = b"16777216\n9223372036854775808\n0\n-4\n11\n313\n99\n35\n6\n"
RECOVERED = b"16777220\n9223373136366403584\n-4\n0\n8\n3238\n12\n57\n5\n"
# The mixed values pack (126, 0) and (165, 1) in two 32-bit halves.
# Global initialization copies 1, closes the local mark (2), runs defer (3), then copies 123.
# Two shifted views observe element 3 before and after the write.
# The next read is past the slice but still inside the array, so it returns the slice length.
# The selected slice then contributes either (143+4)/1 or (59+3)/2.
LEFT = b"368\n399\n4\n147\n123\n28\n5323145\n459\n541165879296\n"
RIGHT = b"369\n398\n4\n31\n123\n31\n5323456\n388\n708669603841\n"
# Each iteration records its opening tag, 9 on fallthrough, then deferred 8 and the closing tag.
CLEANUP = (b"1981282383\n", b"19812982383484\n")
CASES = (
    ("success", LEFT + b"-9223372036854775808\n0\n0\n-4\n" + FLOATS + SUCCESS + CLEANUP[0], None),
    ("early return", RIGHT + b"4611686018427387904\n0\n1\n-2\n" + FLOATS + RECOVERED + CLEANUP[1], None),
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
    ("division after both indices", b"", 16),
    ("short byte view", b"382\n385\n4\n", 5),
    ("long byte view", b"383\n384\n4\n", 16),
)


def cutover(compiler):
    result = subprocess.run([compiler, "check", "--json", "--no-cache", "--safety-cfg-cutover", SOURCE],
                            cwd=ROOT, capture_output=True, timeout=30)
    if result.returncode or result.stderr:
        raise ValueError(f"{compiler} cutover failed: {result.stdout!r} {result.stderr!r}")
    report = json.loads(result.stdout, object_pairs_hook=unique_fields)
    if rows := check_report(report, result.returncode, require_solver_work=True):
        raise ValueError(f"{compiler} unexpected cutover diagnostics: {rows}")
    marker = report["safety_cfg_cutover"]
    source = (ROOT / SOURCE).resolve()
    functions = function_coverage(marker, source, ROOT)
    globals_ = global_coverage(marker, source, ROOT)
    math = (ROOT / "std/math.qq").resolve()
    if functions.keys() != globals_.keys() or math not in functions or not functions[math][2]:
        raise ValueError(f"{compiler} incomplete file coverage for {SOURCE} and its imports")
    # Imported math functions alone would satisfy the nonzero solver count.
    if functions[source][1] or functions[source][2] < 18 or globals_[source] != 2:
        raise ValueError(f"{compiler} incomplete coverage of {SOURCE}")
    return functions, globals_, marker["fns_checked"]


def commands(stage0, selfhost, wasmtime, tmp, reference, probe):
    for label, compiler in (("stage0-interp", stage0), ("interp", selfhost)):
        yield label, [compiler, "run", "--release", "-t", "interp", SOURCE, "--"]
    for label, compiler in (("stage0-c11", stage0), ("selfhost-c11", selfhost)):
        c_file, binary = tmp / f"{label}.c", tmp / label
        subprocess.run([compiler, "build", "--release", "-t", "c11", "-o", c_file, SOURCE],
                       cwd=ROOT, timeout=30, check=True)
        subprocess.run([shutil.which("clang") or "cc", *C11_FLAGS, c_file, "-lm", "-pthread", "-o", binary],
                       cwd=ROOT, timeout=30, check=True)
        yield label, [binary]

    for target in (*TARGETS, "wasm32-wasi"):
        runner = (wasmtime, "run") if target == "wasm32-wasi" else direct_runner(target, ROOT)
        if runner is None:
            raise RuntimeError(f"no runner for {target}")
        binary = tmp / target
        proof, _ = verify(selfhost, SOURCE, target, output=binary, probe=probe)
        reference = source_facts(proof, reference, SOURCE, target)
        yield target, [*runner, binary]
        if target == "x86_64-linux":
            mir = tmp / f"{target}-mir"
            selected, changed = check_mir(selfhost, SOURCE, target, proof, output=mir, probe=probe)
            # Keep a witness that the second run exercises different code.
            if not selected or not changed:
                raise ValueError("parity program did not exercise distinct MIR code")
            yield mir.name, [*runner, mir]


def diagnostics(target, argc, code, lines):
    if code is None or target == "wasm32":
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

    if argc in (15, 16):
        name, caller, site = "select_byte", line("  print_u(pick("), line(" ((view[i]")
    elif argc in (12, 13, 14):
        name, caller = "pair", line(" if n>=12:")
        site = line({12: " first=s[", 13: " second=s[", 14: " (first+second)/d"}[argc])
    elif argc in (9, 10):
        name, caller = "mix", line(" if n>=9:")
        site = line(" (v/d)<<32" if argc == 9 else " v=(x^")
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


@dataclass(frozen=True)
class Outcome:
    status: int
    output: bytes
    diagnostic: bytes = b""
    error: int | str | None = None


def outcomes(target, lines=None):
    if lines is None:
        lines = (ROOT / SOURCE).read_text(encoding="utf-8").splitlines()
    return [
        Outcome(47 if error is None else 1, output, diagnostics(target, i, error, lines), error)
        for i, (_, output, error) in enumerate(CASES, 1)
    ]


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
    stage0, selfhost = args.stage0.resolve(), args.selfhost.resolve()
    if cutover(stage0) != cutover(selfhost):
        raise ValueError(f"compilers disagree on SCFG coverage of {SOURCE} and its imports")
    lines = (ROOT / SOURCE).read_text(encoding="utf-8").splitlines()
    failures = 0
    with tempfile.TemporaryDirectory() as name:
        tmp = Path(name)
        direct = direct_runner("x86_64-linux", ROOT) == ()
        probe = build_probe(selfhost, ROOT, tmp, os.environ, direct=direct)
        wasm = tmp / "wasm32"
        proof, _ = verify(selfhost, SOURCE, "wasm32", output=wasm, probe=probe)
        data = wasm.read_bytes()
        if function_count(data) != proof["verified_functions"]:
            raise ValueError("standalone Wasm function count disagrees with receipt")
        hosted(wasm, data, outcomes("wasm32", lines), args.wasmtime)
        runs = len(CASES)
        reference = source_facts(proof, None, SOURCE, "wasm32")
        for target, command in commands(stage0, selfhost, args.wasmtime, tmp, reference, probe):
            for count, outcome in enumerate(outcomes(target, lines)):
                result = subprocess.run([*command, *(["x"] * count)], cwd=ROOT, capture_output=True, timeout=15)
                actual = result.returncode, result.stdout, result.stderr
                expected = outcome.status, outcome.output, outcome.diagnostic
                runs += 1
                if actual != expected:
                    failures += 1
                    label = CASES[count][0]
                    print(f"FAIL {target} {label} (argc={count + 1}) expected {expected!r}, got {actual!r}",
                          file=sys.stderr)
    print(f"{runs - failures}/{runs} backend parity checks passed")
    return int(failures != 0)


if __name__ == "__main__":
    sys.exit(main())
