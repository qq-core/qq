"""Compare compiler receipts with the verifier's own pass over the emitted bytes."""
import hashlib
import json
from pathlib import Path
import re
import subprocess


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


def check_receipt_schema(d: dict, art_path: Path, expected_target: str, expected_verified: bool):
    assert d.keys() == KEYS, d.keys() ^ KEYS
    # JSON true and 1.0 compare equal to 1 in Python.
    for key in NUMBERS:
        assert type(d[key]) is int and 0 <= d[key] < 1 << 64, (key, d[key])
    assert d["schema"] == 1
    assert isinstance(d["compiler"], str) and d["compiler"]
    assert d["target"] == expected_target
    assert type(d["release"]) is bool
    assert re.fullmatch(r"[0-9a-f]{64}", d["source_sha256"])
    art = art_path.read_bytes()
    assert d["artifact_bytes"] == len(art)
    assert d["artifact_sha256"] == hashlib.sha256(art).hexdigest()
    assert d["backend_verified"] is expected_verified
    if expected_verified:
        assert d["verified_functions"] > 0 and d["verified_instructions"] > 0
    else:
        assert all(d[key] == 0 for key in COUNTERS), d


def build_receipt(qq, target, source, path, env, *, verified=True):
    args = ["--verify-output"] if verified else []
    result = subprocess.run(
        [qq, "build", "--release", "-t", target, *args, "--receipt", "-", "-o", path, source],
        stdout=subprocess.PIPE, check=True, env=env, timeout=60,
    )
    proof = json.loads(result.stdout)
    check_receipt_schema(proof, path, target, verified)
    assert proof["release"] is True
    return proof


def replay_receipt(qq, probe, target, source, output, env, *, raw_data=b""):
    checked = build_receipt(qq, target, source, output, env)
    size = 0
    if target == "riscv32-raw":
        # Recover the code boundary from the fixture's known data suffix so
        # a truncated instruction count cannot shorten the replay.
        raw = output.read_bytes()
        assert raw_data and raw.endswith(raw_data), target
        size = len(raw) - len(raw_data)
        assert size > 0 and size % 4 == 0, (target, size)
    counts = subprocess.check_output([probe, target, output, str(size), "counts"], text=True, timeout=10)
    expected = " ".join(str(checked[key]) for key in COUNTERS)
    assert counts == expected + "\n", (target, expected, counts)

    plain = output.with_name(output.name + "_plain")
    unchecked = build_receipt(qq, target, source, plain, env, verified=False)
    assert plain.read_bytes() == output.read_bytes(), target
    # The two receipts must describe the same source, build settings and artifact.
    for key in KEYS.difference(COUNTERS, {"backend_verified"}):
        assert checked[key] == unchecked[key], (target, key, checked[key], unchecked[key])
    return checked
