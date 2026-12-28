#!/usr/bin/env python3
"""Compare both interpreters, both C11 compilers, direct targets and MIR."""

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
from test_verify_programs import check_mir, elf_text, source_facts, verify
from verify_receipts import build_probe
from wasm_parity import function_count, hosted

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "bench/backend_parity.qq"
TYPED_OPTIONAL = "bench/fixtures/backend_typed_optional.qq"
FALLIBLE_MOVE = "bench/fixtures/backend_fallible_move.qq"
LOOP_HEADERS = "bench/fixtures/backend_loop_headers.qq"
TEMP_CLEANUP = "bench/fixtures/backend_temp_field_borrow.qq"
# Match both production C linkers even on hosts with fused multiply-add.
C11_FLAGS = ("-std=c11", "-O2", "-fno-strict-aliasing", "-ffp-contract=off")
# The oracle is independent of the interpreter. A shared cleanup bug can affect every path.
# Owners record their tags on construction and close. The trace starts with outer (5), temporary (3),
# index (2) and temporary close (3). Success (1) precedes defer (4) and outer close (5). Recovery (6) follows.
FLOATS = b"9223372036854775808\n18446744073709551615\n0\n"
# The second index is 2^32. Close the temporary before recording the lazy fallback (8).
# On the first run the callback returns none at 5, so the capture never records 7.
# Signed narrowing crosses the i8 minimum and i32 maximum. The middle result wraps at 2^16.
SUCCESS = b"16777216\n9223372036854775808\n0\n-4\n-128\n65535\n-2147483648\n11\n313\n99\n35\n6\n"
RECOVERED = b"16777220\n9223373136366403584\n-4\n0\n127\n0\n2147483647\n8\n3238\n12\n57\n5\n"
# The mixed values pack (126, 0) and (165, 1) in two 32-bit halves.
# Global initialization copies 1, closes the local mark (2), runs defer (3), then copies 123.
# Two shifted views observe element 3 before and after the write.
# The next read is past the slice but still inside the array, so it returns the slice length.
# The selected slice then contributes either (143+4)/1 or (59+3)/2.
LEFT = b"368\n399\n4\n147\n123\n28\n5323145\n459\n541165879296\n"
RIGHT = b"369\n398\n4\n31\n123\n31\n5323456\n388\n708669603841\n"
# Each iteration records its opening tag, 9 on fallthrough, then deferred 8 and the closing tag.
CLEANUP = (b"1981282383\n", b"19812982383484\n")
# Evaluate arguments in source order (2127), read them in parameter order (1270), then close (721).
# If the index fails, close only the earlier arguments (12) before defer (8) and the catch (9).
NAMED = (b"212712707218\n", b"2121289\n")
# Construct both owners (46), record the argument count (1 or 2) and close in reverse order (64).
# Read the trace immediately after the projection. Closing clears the selected tag.
PROJECTED = (b"46164\n4\n", b"46264\n6\n")
# The widened results are zero and 2**-149. Each negative result retains its sign bit.
F32_UNDERFLOW = tuple(f"{bits}\n{bits | (1 << 63)}\n".encode() for bits in (0, 0x36A0_0000_0000_0000))
CASES = (
    ("success", LEFT + b"-9223372036854775808\n0\n0\n-4\n" + FLOATS + F32_UNDERFLOW[0] + SUCCESS
                + CLEANUP[0] + NAMED[0] + PROJECTED[0], None),
    ("early return", RIGHT + b"4611686018427387904\n0\n1\n-2\n" + FLOATS + F32_UNDERFLOW[1] + RECOVERED
                     + CLEANUP[1] + NAMED[1] + PROJECTED[1], None),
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
    # A failed precondition skips the body. A failed postcondition stops before deferred cleanup.
    ("precondition", b"", 2),
    ("postcondition", b"18\n", 3),
    # On success, defer sees both the creation and close of the temporary (19 * 10 + 19).
    ("contract success", b"19\n209\n20\n", None),
    # Both ends have the same low 32 bits. Only the first fits in the view.
    ("slice end at view length", b"2\n", None),
    ("wide slice end", b"", 5),
)


def cutover(compiler, path, min_functions, expected_globals):
    result = subprocess.run([compiler, "check", "--json", "--no-cache", "--safety-cfg-cutover", path],
                            cwd=ROOT, capture_output=True, timeout=30)
    if result.returncode or result.stderr:
        raise ValueError(f"{compiler} cutover failed: {result.stdout!r} {result.stderr!r}")
    report = json.loads(result.stdout, object_pairs_hook=unique_fields)
    if rows := check_report(report, result.returncode, require_solver_work=True):
        raise ValueError(f"{compiler} unexpected cutover diagnostics: {rows}")
    marker = report["safety_cfg_cutover"]
    source = (ROOT / path).resolve()
    functions = function_coverage(marker, source, ROOT)
    globals_ = global_coverage(marker, source, ROOT)
    math = (ROOT / "std/math.qq").resolve()
    if functions.keys() != globals_.keys() or (path == SOURCE and (math not in functions or not functions[math][2])):
        raise ValueError(f"{compiler} incomplete file coverage for {path} and its imports")
    # Imported math functions alone would satisfy the nonzero solver count.
    _, empty, checked = functions[source]
    if empty or checked < min_functions or globals_[source] != expected_globals:
        raise ValueError(f"{compiler} incomplete coverage of {path}: {functions[source]}, {globals_[source]} globals")
    # Also check the two row callbacks or the instantiated retry and its closure.
    if path in (TYPED_OPTIONAL, FALLIBLE_MOVE) and marker["fns_checked"] < checked + 2:
        raise ValueError(f"{compiler} missing closure or generic coverage for {path}")
    return functions, globals_, marker["fns_checked"]


def commands(stage0, selfhost, wasmtime, tmp, reference, probe, *, source, release):
    flags = ("--release",) if release else ()
    for label, compiler in (("stage0-interp", stage0), ("interp", selfhost)):
        yield label, [compiler, "run", *flags, "-t", "interp", source, "--"]
    for label, compiler in (("stage0-c11", stage0), ("selfhost-c11", selfhost)):
        c_file, binary = tmp / f"{label}.c", tmp / label
        subprocess.run([compiler, "build", *flags, "-t", "c11", "-o", c_file, source],
                       cwd=ROOT, timeout=30, check=True)
        subprocess.run([shutil.which("clang") or "cc", *C11_FLAGS, c_file, "-lm", "-pthread", "-o", binary],
                       cwd=ROOT, timeout=30, check=True)
        yield label, [binary]

    for target in (*TARGETS, "wasm32-wasi"):
        runner = (wasmtime, "run") if target == "wasm32-wasi" else direct_runner(target, ROOT)
        if runner is None:
            raise RuntimeError(f"no runner for {target}")
        binary = tmp / target
        proof, _ = verify(selfhost, source, target, output=binary, probe=probe, release=release)
        reference = source_facts(proof, reference, source, target)
        yield target, [*runner, binary]
        if target == "x86_64-linux":
            output = tmp / f"{target}-mir"
            selected, changed = check_mir(selfhost, source, target, proof, output=output, probe=probe)
            # A change in ELF metadata alone does not exercise different instructions.
            if source == SOURCE and (not selected or not changed or elf_text(binary) == elf_text(output)):
                raise ValueError("parity program did not exercise distinct MIR code")
            yield output.name, [*runner, output]


def diagnostics(target, argc, code, lines, release):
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

    if argc == 21:
        name, caller, site = "slice_end", line("  print_u(slice_end("), line(" s[1..hi].len")
    elif code in (2, 3):
        name, caller, site = "contract", line("  print_u(contract("), line("contract(n ")
    elif argc in (15, 16):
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
    reason = {1: "assert", 2: "req", 3: "ens", 4: "trap", 5: "bounds", 16: "div0"}[code]
    if target == "interp":
        loc = f"{SOURCE}:{site}"
        helper = f"  in {name} ({loc})\n" if name else ""
        return f"qq trap {code} ({reason}) at {loc}\n{helper}  in main ({SOURCE}:{caller})\n".encode()
    if target == "wasm32-wasi":
        return f"qq trap 0x{code:08x}\n".encode()
    if target == "stage0-c11" or (target == "selfhost-c11" and not release):
        return f"qq trap 0x{code:x}\n".encode()
    if not release:
        return f"qq trap 0x{code:02x}\n".encode()
    return f"qq trap 0x{code:02x} ({reason}) at {Path(SOURCE).name}:{site}\n".encode()


@dataclass(frozen=True)
class Outcome:
    status: int
    output: bytes
    diagnostic: bytes = b""
    error: int | str | None = None


def outcomes(target, lines=None, *, release=True):
    if lines is None:
        lines = (ROOT / SOURCE).read_text(encoding="utf-8").splitlines()
    return [
        Outcome(47 if error is None else 1, output, diagnostics(target, i, error, lines, release), error)
        for i, (_, output, error) in enumerate(CASES, 1)
    ]


def primary_cases(target, release):
    return list(zip((case[0] for case in CASES), outcomes(target, release=release)))


def typed_optional_cases(_target, _release=True):
    # The wide error carries (28, 2**32, 4). Recovery adds 284 to the middle word.
    # Call the selected closure on the outer words, then check both captures.
    # A completed iteration prints (5, 6), runs defer (4) and closes its owner (3).
    # The first completed iteration unwraps a present zero.
    # None skips (6) and unwinds both scopes. Only then does the fallback print (7).
    step = b"5\n6\n4\n3\n"
    unwind = b"5\n4\n3\n2\n1\n7\n19\n"
    return [
        ("first loop exit, present zero and row", Outcome(47, unwind + b"0\n7\n4294967300\n11\n7\n18\n18\n100\n")),
        ("second loop exit, absent scalar and row", Outcome(47, step + unwind + b"23\n31\n")),
        ("third loop exit, propagated scalar and row errors",
         Outcome(47, step * 2 + unwind + b"9223372036854775816\n9223372036854775820\n")),
        ("completed loop, locally handled scalar and row errors",
         Outcome(47, step * 3 + b"2\n1\n3\n19\n28\n4294967580\n14\n72\n58\n0\n58\n")),
    ]


def fallible_move_cases(_target, _release=True):
    # The first failure advances the capture from 6 to 7. Clearing the payload high bit gives 12.
    # The retry advances it to 9 on success or resets it to 0 on failure.
    # Both locals and the capture must have closed before the caller handles the propagated error.
    # The borrowed callback copies its slot before closing the temporary (3). Its defer (4) runs
    # before the generic caller's defer (5) and recovery (7) on failure. Only success changes the bias.
    return [
        # Record callback creation (1) and argument evaluation (2). The call records (4) on success.
        # The closure closes (3) before defer (5) and any caller recovery (6).
        # The deferred catch sums its own three words, then the owner closes (3).
        # Caller recovery sees the three pending words unchanged and records (6).
        ("caught error followed by success",
         Outcome(47, b"2\n23\n229\n11\n12435\n4294967308\n44\n53\n25\n8\n123645\n")),
        ("caught error followed by propagation",
         Outcome(47, b"2\n220\n9223372036854775815\n19\n220\n4294967303\n99\n12356\n"
                     b"4294967308\n7\n9223372036854775819\n13\n99\n536\n4294967303\n7\n123457\n")),
    ]


def loop_header_cases(_target, _release=True):
    # Each outer step records its index (1 or 2), evaluated bounds (8), and an entered inner body (9).
    # Step fallthrough records 5. Every exit runs defer (4) and closes the owner (3) before the final 7.
    # The lower bound can exit before either bound records 8. The upper bound sees the lower bound first.
    return [
        ("break from the outer body", Outcome(47, b"1437\n1437\n1437\n18437\n" + b"1437\n" * 3)),
        ("continue the outer body",
         Outcome(47, b"143295437\n" * 2 + b"14328895437\n18432895437\n" + b"143295437\n" * 3)),
        ("run the inner bodies",
         Outcome(47, b"19543295437\n" * 2 + b"188954328895437\n1895432895437\n" + b"19543295437\n" * 3)),
    ]


def temp_cleanup_cases(_target, _release):
    # Evaluate the owner (1) and later argument (3) in order. The callee reads it (5) before close (2).
    # The later argument can skip the call. Close runs before defer (6) and any recovery (7).
    # In the moved cases preserve each row word, including the exact negative zero or subnormal bits.
    closed = 0x1_0000_0002 ^ 0x3ff0_0000_0000_0000 ^ 0x8000_0000_0000_0006
    moved = (
        ("some with negative zero", (4294967303, 9223372036854775808, 9223372036854775829), 13526),
        ("later argument returns a wide error", (4294967299, 9223372036854775810, 9223372036854775817), 13267),
        ("none after the close", (19,), 13526),
        ("callee returns a wide error", (4294967306, 9223372036854775817, 9223372036854775838), 135267),
        ("some with a negative subnormal", (4294967307, 9223372036854775809, 9223372036854775841), 13526),
    )
    return [
        ("borrow returns a value", Outcome(47, b"7\n13526\n")),
        ("later argument returns an error during borrow", Outcome(47, b"4294967301\n13267\n")),
        ("callee returns an error after borrow", Outcome(47, b"9223372036854775810\n135267\n")),
        *((label, Outcome(47, "".join(f"{word}\n" for word in (*words, closed, trace)).encode()))
          for label, words, trace in moved),
    ]


def exercise_matrix(stage0, selfhost, wasmtime, tmp, probe, source, cases, *, release):
    tmp.mkdir()
    wasm = tmp / "wasm32"
    proof, _ = verify(selfhost, source, "wasm32", output=wasm, probe=probe, release=release)
    data = wasm.read_bytes()
    if function_count(data) != proof["verified_functions"]:
        raise ValueError("standalone Wasm function count disagrees with receipt")
    standalone = cases("wasm32", release)
    labels = [label for label, _ in standalone]
    if not labels or len(set(labels)) != len(labels):
        raise ValueError(f"{source} requires distinct parity cases")
    hosted(wasm, data, [outcome for _, outcome in standalone], wasmtime)
    runs, failures = len(standalone), 0
    reference = source_facts(proof, None, source, "wasm32")
    paths = commands(stage0, selfhost, wasmtime, tmp, reference, probe, source=source, release=release)
    # Check the required paths independently of the target list used to build them.
    remaining = {"stage0-interp", "interp", "stage0-c11", "selfhost-c11", "x86_64-linux", "x86_64-linux-mir",
                 "aarch64-linux", "riscv64-linux", "wasm32-wasi"}
    for target, command in paths:
        if target not in remaining:
            raise ValueError(f"{source} unexpected or repeated parity target {target}")
        remaining.remove(target)
        rows = cases(target, release)
        if [label for label, _ in rows] != labels:
            raise ValueError(f"{source} mismatched parity cases for {target}")
        for count, (label, outcome) in enumerate(rows):
            result = subprocess.run([*command, *(["x"] * count)], cwd=ROOT, capture_output=True, timeout=15)
            actual = result.returncode, result.stdout, result.stderr
            expected = outcome.status, outcome.output, outcome.diagnostic
            runs += 1
            if actual != expected:
                failures += 1
                print(f"FAIL {tmp.name} {target} {label} (argc={count + 1}) expected {expected!r}, got {actual!r}",
                      file=sys.stderr)
    if remaining:
        raise ValueError(f"{source} missing parity targets {sorted(remaining)}")
    return runs - failures, runs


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
    passed = total = 0
    with tempfile.TemporaryDirectory() as name:
        tmp = Path(name).resolve()
        direct = direct_runner("x86_64-linux", ROOT) == ()
        probe = build_probe(selfhost, ROOT, tmp, os.environ, direct=direct)
        for label, source, cases, functions, globals_ in (
            ("primary", SOURCE, primary_cases, 28, 2),
            ("typed", TYPED_OPTIONAL, typed_optional_cases, 7, 0),
            ("fallible-move", FALLIBLE_MOVE, fallible_move_cases, 15, 1),
            ("loop-headers", LOOP_HEADERS, loop_header_cases, 5, 1),
            ("temp-cleanup", TEMP_CLEANUP, temp_cleanup_cases, 13, 2),
        ):
            coverage = cutover(stage0, source, functions, globals_)
            if coverage != cutover(selfhost, source, functions, globals_):
                raise ValueError(f"compilers disagree on SCFG coverage of {source} and its imports")
            for release in (False, True):
                profile = label + ("-release" if release else "-dev")
                ok, runs = exercise_matrix(stage0, selfhost, args.wasmtime, tmp / profile, probe, source, cases,
                                           release=release)
                print(f"{ok}/{runs} {profile} parity checks passed", flush=True)
                total += runs
                passed += ok
    print(f"{passed}/{total} backend parity checks passed")
    return int(passed != total)


if __name__ == "__main__":
    sys.exit(main())
