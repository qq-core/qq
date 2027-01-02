#!/usr/bin/env python3
"""Check implicit field assignment diagnostics in both compilers."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
HINT = "name 'flags' resolves to receiver field 'self.flags'"
MISMATCH = "type mismatch: expected 'uint', got 'str'"
LOCAL_HINT = "Declare a local with an explicit type or use a different name"
IMPLICIT_MISMATCH = f"{MISMATCH} ({HINT}. {LOCAL_HINT})"
WITH_MISMATCH = f"{MISMATCH} (name 'flags' resolves to a field introduced by 'with'. {LOCAL_HINT})"
COALESCE = "coalescing assignment '??=' requires an optional target"

POINTER = """main(): return
write(slots *uint[6], pos, x uint) uses mem:
 slots[pos] = x
"""
ARRAY_MISMATCH = "type mismatch: expected 'uint[6]', got 'uint'"
READ = """main(): return
read(slots const *uint[6], pos uint) uint uses mem:
 slots[pos]
"""
READ_MISMATCH = "type mismatch: expected 'uint', got 'uint[6]'"
ELEMENT = " (use '(*slots)[pos]' for one element)"

CASES = {
    "reader": READ,
    "reader_fixed": READ.replace("slots[pos]", "(*slots)[pos]"),
    "reader_past_end": READ.replace("[pos]", "[6]"),
    "reader_rows": READ.replace("const *uint[6]", "[]uint[6]"),
    "reader_wrong_type": READ.replace(") uint uses", ") str uses"),
    "pointer": POINTER,
    "pointer_fixed": POINTER.replace("slots[pos]", "(*slots)[pos]"),
    "past_end": POINTER.replace("[pos]", "[6]"),
    "rows": POINTER.replace("*uint[6]", "[]uint[6]"),
    "bare_bad": """struct S: flags uint
S.set():
 flags = "bad"
main():
 s = S{0}
 s.set()
""",
    "bare_valid": """struct S: flags uint
S.set(v uint):
 flags = v
main():
 s = S{0}
 s.set(7)
""",
    "typed_local": """struct S: flags uint
S.set():
 flags uint = "bad"
main():
 s = S{0}
 s.set()
""",
    "explicit_field": """struct S: flags uint
S.set():
 self.flags = "bad"
main():
 s = S{0}
 s.set()
""",
    "bad_coalesce_target": """struct S: flags uint
S.set():
 flags ??= 1
main():
 s = S{0}
 s.set()
""",
    "bad_coalesce_target_and_value": """struct S: flags uint
S.set():
 flags ??= "bad"
main():
 s = S{0}
 s.set()
""",
    "with_bad": """struct S: flags uint
set(s *S):
 with s
 flags = "bad"
main():
 s = S{0}
 set(&s)
""",
    "with_typed_local": """struct S: flags uint
check(s *S) bool:
 with s
 flags str = "local"
 flags == "local" && s.flags == 7
main() uint:
 s = S{7}
 if check(&s): 0 else: 1
""",
    "with_explicit_field": """struct S: flags uint
set(s *S):
 with s
 s.flags = "bad"
main():
 s = S{0}
 set(&s)
""",
}

EXPECTED = {
    "reader": (READ_MISMATCH + ELEMENT,),
    "reader_fixed": (),
    "reader_past_end": (READ_MISMATCH,),
    "reader_rows": (READ_MISMATCH,),
    "reader_wrong_type": ("type mismatch: expected 'str', got 'uint[6]'",),
    "pointer": (ARRAY_MISMATCH + ELEMENT,),
    "pointer_fixed": (),
    "past_end": (ARRAY_MISMATCH,),
    "rows": (ARRAY_MISMATCH,),
    "bare_bad": (IMPLICIT_MISMATCH,),
    "bare_valid": (),
    "typed_local": (MISMATCH,),
    "explicit_field": (MISMATCH,),
    "bad_coalesce_target": (COALESCE,),
    "bad_coalesce_target_and_value": (COALESCE, IMPLICIT_MISMATCH),
    "with_bad": (WITH_MISMATCH,),
    "with_typed_local": (),
    "with_explicit_field": (MISMATCH,),
}


def invoke(exe, args, source, env):
    return subprocess.run(
        [str(exe), *args, str(source)], cwd=source.parent, env=env,
        capture_output=True, text=True, timeout=60,
    )


def payload(result):
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise AssertionError(f"invalid JSON: {result.stdout!r} {result.stderr!r}") from exc


def check_array_edits(exe, source, env):
    # Read and write in the same group, with a caller that inherits the indexing effect.
    body = ("read(p const *int[9], i uint) int: p[i]\n"
            "write(p *int[9], x int): p[0x2] = x\n"
            "main() int:\n a int[9]\n write(&a, 5)\n read(&a, 2)\n")
    original = body.encode()
    repaired = original.replace(b"p[", b"(*p)[")
    spans = [original.index(b"p[i]"), original.index(b"p[0x2]")]
    fixes = [dict(line=n, p=[i, i + 1], old="p", new="(*p)") for n, i in enumerate(spans, 1)]
    for flags in ([], ["--safety-cfg-cutover"]):
        source.write_bytes(original)
        args = ["check", "--json", "--fix", *flags]
        preview = payload(invoke(exe, [*args, "--dry-run"], source, env))
        found = [row.get("fix") for row in preview["errors"] if row.get("validated")]
        if found != fixes or source.read_bytes() != original:
            raise AssertionError((exe, flags, preview))
        fixed = invoke(exe, [*args, "--atomic"], source, env)
        if fixed.returncode or source.read_bytes() != repaired:
            raise AssertionError((exe, flags, fixed.stdout, fixed.stderr))
        # A remaining error prevents publishing either edit.
        blocked = original + b'other() int: "x"\n'
        source.write_bytes(blocked)
        result = invoke(exe, [*args, "--atomic"], source, env)
        if result.returncode != 1 or source.read_bytes() != blocked or payload(result).get("fixed"):
            raise AssertionError((exe, flags, result.stdout))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-qqc", "--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--old-qqc", type=Path)
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    args.candidate_qqc = args.candidate_qqc.resolve()
    if args.old_qqc:
        args.old_qqc = args.old_qqc.resolve()
    args.selfhost = args.selfhost.resolve()
    args.std = args.std.resolve()
    env = dict(os.environ, QQ_STD=str(args.std.resolve()), QQ_NO_CACHE="1")
    failures = []

    with tempfile.TemporaryDirectory(prefix="qq-receiver-field-") as scratch:
        for exe in (args.candidate_qqc, args.selfhost):
            check_array_edits(exe, Path(scratch) / "main.qq", env)
        for name, source_text in CASES.items():
            source = Path(scratch) / f"{name}.qq"
            source.write_text(source_text, encoding="utf-8")
            for flags in ((), ("--safety-cfg-cutover",)):
                command = ["check", "--json", *flags]
                candidate = invoke(args.candidate_qqc, command, source, env)
                selfhost = invoke(args.selfhost, command, source, env)
                if (candidate.returncode, candidate.stdout, candidate.stderr) != (
                    selfhost.returncode, selfhost.stdout, selfhost.stderr
                ):
                    failures.append(f"{name} JSON parity failed for {flags}")
                data = payload(candidate)
                line = 4 if name.startswith("with_") else 3
                expected = [("E116", line, 2, message) for message in EXPECTED[name]]
                errors = [(d["code"], d["line"], d["col"], d["msg"]) for d in data.get("errors", [])]
                if candidate.returncode != bool(expected) or data["ok"] != (not expected) or errors != expected:
                    failures.append(f"{name} unexpected diagnostics for {flags}: {candidate.stdout}")

            candidate = invoke(args.candidate_qqc, ["check", "--compact"], source, env)
            selfhost = invoke(args.selfhost, ["check", "--compact"], source, env)
            if (candidate.returncode, candidate.stdout, candidate.stderr) != (
                selfhost.returncode, selfhost.stdout, selfhost.stderr
            ):
                failures.append(f"{name} compact parity failed")
            if name in ("pointer", "reader") and EXPECTED[name][0] not in candidate.stdout:
                failures.append(f"missing element hint in compact mode: {candidate.stdout}")

        if args.old_qqc:
            old = invoke(args.old_qqc, ["check", "--json"], Path(scratch) / "bare_bad.qq", env)
            old_data = payload(old)
            old_msg = old_data["errors"][0]["msg"] if old_data.get("errors") else ""
            if old.returncode != 1 or HINT in old_msg:
                failures.append(f"sealed Stage 0 unexpectedly contains the new hint: {old.stdout}")

    if failures:
        raise SystemExit("\n".join(failures))
    print("PASS receiver-field diagnostics across Stage 0 and Selfhost in ordinary, cutover, and compact modes")


if __name__ == "__main__":
    main()
