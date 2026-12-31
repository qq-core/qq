"""Compare compiler receipts with the verifier's own pass over the emitted bytes."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess

if __package__:
    from .wasm_sections import receipt_counts
else:
    from wasm_sections import receipt_counts


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


def check_test_report(raw, expected, target, *, verify, release, label):
    """Match every selected case and, when requested, one verified driver per nonempty file."""
    try:
        report = json.loads(raw, object_pairs_hook=unique_fields)
        if not isinstance(report, dict):
            raise ValueError("expected an object")
        cases = report.get("cases", []) if not expected else report["cases"]
        if not isinstance(cases, list) or any(not isinstance(case, dict) for case in cases):
            raise ValueError("cases must be a list of objects")
        actual = Counter((case["file"], case["name"]) for case in cases)
        counts = report["total"], report["passed"], report["failed"], report.get("skipped", 0)
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"{label} {target} emitted malformed test JSON: {error}\n{raw}") from error
    if any(type(n) is not int for n in counts):
        raise ValueError(f"{label} {target} emitted non-integer test counts: {report}")
    if verify:
        drivers = len({path for path, _ in expected})
        count = report.get("verified_drivers")
        if (report.get("target") != target or report.get("release") is not release
                or (report.get("backend_verified") is not True if drivers else "backend_verified" in report)
                or type(count) is not int or count != drivers):
            profile = "release" if release else "dev"
            raise ValueError(f"{label} {target} expected {drivers} verified {profile} drivers: {report}")
    total = sum(expected.values())
    if (actual != expected or counts != (total, total, 0, 0)
            or any(case.get("ok") is not True or case.get("skipped", False) is not False for case in cases)):
        raise ValueError(f"{label} {target} incomplete test report: {report}")
    return total


PROBE_QQ = """\
import receipt
main() int uses io alloc mem:
 if os.argc()<3: return 2
 tgt=os.argv(1);path=os.argv(2)
 data=fs.read_all(path) !_ {io.eprintln("read error");return 2}
 code_len=if os.argc()>3: str.parse_u64(os.argv(3)) !_ {io.eprintln("bad code length");return 2} else: 0
 r=receipt.verify_bytes(tgt,data.as_str(),code_len)
 if !r.ok {receipt.print_verify_err(r);return 1}
 if os.argc()==5&&os.argv(4)=="counts":
  io.println(f"{r.fns} {r.insns} {r.branches} {r.syscalls} {r.indirect_calls}")
 else: io.println(f"OK fns={r.fns} insns={r.insns} br={r.branches}")
 0
"""

COUNTERS = ("verified_functions", "verified_instructions", "verified_branches",
            "verified_syscalls", "verified_indirect_calls")
NUMBERS = ("schema", "artifact_bytes", "bounds_proved", "bounds_retained",
           "reachable_trust_count", "reachable_extern_count", *COUNTERS)
KEYS = {"compiler", "target", "release", "source_sha256", "artifact_sha256", "backend_verified", *NUMBERS}


STACK_NUMBERS = ("machine_stack_limit_bytes", "machine_stack_peak_bytes")
STACK_KEYS = {*STACK_NUMBERS, "machine_stack_exception_frames_excluded"}
STACK_TARGETS = {"aarch64-raw", "riscv32-raw", "thumbv7em-raw"}


def check_receipt_schema(d: dict, art_path: Path, expected_target: str, expected_verified: bool, *, stack_limit=None):
    if not isinstance(d, dict):
        raise ValueError("receipt must be a JSON object")
    has_stack = bool(d.keys() & STACK_KEYS)
    keys = KEYS | STACK_KEYS if has_stack else KEYS
    if d.keys() != keys:
        raise ValueError(f"incorrect receipt fields {sorted(d.keys() ^ keys, key=repr)}")
    # JSON booleans and floats compare equal to integers in Python.
    for key in ((*NUMBERS, *STACK_NUMBERS) if has_stack else NUMBERS):
        value = d[key]
        if type(value) is not int or not 0 <= value < 1 << 64:
            raise ValueError(f"invalid receipt {key} {value!r}")
    if d["schema"] != 1:
        raise ValueError(f"unsupported receipt schema {d['schema']}")
    if not isinstance(d["compiler"], str) or not d["compiler"]:
        raise ValueError("invalid receipt compiler")
    if d["target"] != expected_target:
        raise ValueError(f"receipt target {d['target']!r} does not match {expected_target!r}")
    if type(d["release"]) is not bool:
        raise ValueError("invalid receipt release flag")
    source_digest = d["source_sha256"]
    if not isinstance(source_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", source_digest):
        raise ValueError("invalid receipt source digest")
    if type(d["backend_verified"]) is not bool or d["backend_verified"] is not expected_verified:
        raise ValueError(f"receipt verification flag {d['backend_verified']!r} does not match {expected_verified}")
    if has_stack:
        if not expected_verified or expected_target not in STACK_TARGETS:
            raise ValueError("machine stack fields require a verified bare-metal receipt")
        if d["machine_stack_peak_bytes"] > d["machine_stack_limit_bytes"]:
            raise ValueError("receipt machine stack peak exceeds its limit")
        if d["machine_stack_exception_frames_excluded"] is not True:
            raise ValueError("receipt must exclude machine stack exception frames")
    elif stack_limit is not None or (expected_verified and expected_target == "thumbv7em-raw"):
        raise ValueError("receipt is missing machine stack fields")
    if stack_limit is not None and d["machine_stack_limit_bytes"] != stack_limit:
        raise ValueError("receipt machine stack limit does not match the requested limit")
    if expected_verified:
        if not (d["verified_functions"] and d["verified_instructions"]):
            raise ValueError("verified receipt has no functions or instructions")
    elif any(d[key] for key in COUNTERS):
        raise ValueError("unverified receipt contains verifier counts")
    art = art_path.read_bytes()
    if d["artifact_bytes"] != len(art):
        raise ValueError("receipt artifact size does not match the file")
    if d["artifact_sha256"] != hashlib.sha256(art).hexdigest():
        raise ValueError("receipt artifact digest does not match the file")
    return art


def build_probe(qq, root, tmp, env, *, direct=False, target="x86_64-linux"):
    source = tmp / "probe.qq"
    source.write_text(PROBE_QQ, encoding="utf-8")
    probe = tmp / "probe"
    # The first source sets the package root for transitive compiler imports.
    flags = ("-t", target, "--verify-output") if direct else ("-t", "native", "-O2")
    subprocess.run([qq, "build", "--release", *flags, "-o", probe,
                    root / "selfhost/src/receipt.qq", source], cwd=root, env=env, check=True, timeout=60)
    return probe


def build_receipt(qq, probe, target, source, path, env, *, release=True, debug=False, receipt=None,
                  raw_data=b"", cwd=None):
    args = ["--release"] if release else []
    if debug:
        args.append("--debug")
    if probe is not None:
        args.append("--verify-output")
    result = subprocess.run(
        [qq, "build", *args, "-t", target, "--receipt", receipt or "-", "-o", path, source],
        stdout=subprocess.PIPE, check=True, cwd=cwd, env=env, timeout=60,
    )
    data = result.stdout if receipt is None else receipt.read_bytes()
    proof = json.loads(data, object_pairs_hook=unique_fields)
    check_receipt_schema(proof, path, target, probe is not None)
    if proof["release"] is not release:
        raise ValueError(f"{target} {path} receipt has the wrong profile")
    if probe is not None:
        replay_counts(probe, target, path, proof, raw_data=raw_data)
    return proof


def check_wasm_counts(data, checked):
    # A replay uses the compiler's verifier. Also count directly from the module
    # so that a shared accounting error cannot make the two reports agree.
    actual = tuple(checked[key] for key in COUNTERS)
    expected = receipt_counts(data)
    if actual != expected:
        raise ValueError(f"Wasm receipt counts {actual} differ from module counts {expected}")


def verified_wasm(raw, output, target, release):
    proof = json.loads(raw, object_pairs_hook=unique_fields)
    data = check_receipt_schema(proof, output, target, True)
    if proof["release"] is not release:
        raise ValueError(f"{target} {output} receipt has the wrong profile")
    check_wasm_counts(data, proof)
    return proof


def replay_counts(probe, target, output, checked, *, raw_data=b""):
    size = 0
    if target in ("wasm32", "wasm32-wasi", "web"):
        check_wasm_counts(output.read_bytes(), checked)
    if target == "riscv32-raw":
        # Recover the code boundary from the fixture's known data suffix so
        # a truncated instruction count cannot shorten the replay.
        raw = output.read_bytes()
        if not raw_data or not raw.endswith(raw_data):
            raise ValueError(f"{target}: artifact does not end with the fixture data")
        size = len(raw) - len(raw_data)
        if size <= 0 or size % 4:
            raise ValueError(f"{target}: invalid code size {size} before fixture data")
    counts = subprocess.check_output([probe, target, output, str(size), "counts"], text=True, timeout=10)
    expected = " ".join(str(checked[key]) for key in COUNTERS)
    if counts != expected + "\n":
        raise ValueError(f"{target} {output} receipt counts {expected} differ from verifier replay {counts!r}")


def replay_receipt(qq, probe, target, source, output, env, *, raw_data=b"", release=True, debug=False, cwd=None):
    if probe is None:
        raise ValueError(f"{target} requires a verifier probe for receipt replay")
    checked = build_receipt(qq, probe, target, source, output, env, raw_data=raw_data,
                            release=release, debug=debug, cwd=cwd)
    plain = output.with_name(output.name + "_plain")
    unchecked = build_receipt(qq, None, target, source, plain, env, release=release, debug=debug, cwd=cwd)
    if plain.read_bytes() != output.read_bytes():
        raise ValueError(f"{target} {output} verification changed the image")
    # The two receipts must describe the same source, build settings and artifact.
    for key in sorted(KEYS.difference(COUNTERS, {"backend_verified"})):
        if checked[key] != unchecked[key]:
            raise ValueError(f"{target} {output} verification changed receipt field {key}")
    return checked
