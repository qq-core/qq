#!/usr/bin/env python3
"""Check that a deferred owner transfer is only suggested for a verified SDK path."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from test_diag_display_columns import ROOT


SOURCE = """import std/str as text
import std/vec as arr
empty_done(b text.Buf) uses alloc:
 assert(b.len==0&&b.cap==0)
 b.close()
space_done(b text.Buf) uses alloc:
 assert(b.len==0&&b.cap>=5)
 b.close()
fresh_done(v arr.Vec<uint>) uses alloc:
 assert(v.len==0&&v.cap==0)
 v.close()
zeros_done(v arr.Vec<uint>) uses alloc:
 assert(v.len==2&&v[0]==0&&v[1]==0)
 v.close()
finish(b text.Buf) uses alloc:
 assert(b.as_str()=="héllo")
 b.close()
reserve_done(v arr.Vec<uint>) uses alloc:
 assert(v.len==0&&v.cap>=3)
 v.close()
finish_vec(v arr.Vec<uint>) uses alloc:
 assert(v.len==3&&v[0]==17&&v[1]==29&&v[2]==43)
 v.close()
blank() uses alloc:
 empty=text.buf_new()
 defer empty.close()
 empty_done(empty)
room() uses alloc:
 space=text.buf_with_cap(5)
 defer space.close()
 space_done(space)
buffered() uses alloc:
 greeting=text.buf_from("héllo")
 defer greeting.close()
 finish(greeting)
fresh() uses alloc:
 spare=arr.new<uint>()
 defer spare.close()
 fresh_done(spare)
reserved() uses alloc:
 ids=arr.with_cap<uint>(3)
 defer ids.close()
 reserve_done(ids)
zeroed() uses alloc:
 zeros=arr.zeros<uint>(2)
 defer zeros.close()
 zeros_done(zeros)
values() uses alloc:
 items=arr.from<uint>([17,29,43])
 defer items.close()
 finish_vec(items)
main() uses alloc:
 blank()
 room()
 buffered()
 fresh()
 reserved()
 zeroed()
 values()
""".replace("\n", "\r\n").encode()

BUFFER_REPAIRS = ("empty.take()", "space.take()", "greeting.take()")
REPAIRS = BUFFER_REPAIRS + ("spare.take()", "ids.take()", "zeros.take()", "items.take()")
CLEANUPS = tuple(i for i, line in enumerate(SOURCE.splitlines(), 1) if line.startswith(b" defer "))
CUTOVER = "--safety-cfg-cutover"


def invoke(binary, source, sdk, *command, status=0):
    run = subprocess.run(
        [binary, *command, source.name],
        cwd=source.parent, env=dict(os.environ, QQ_STD=str(sdk)),
        capture_output=True, timeout=45,
    )
    if not (run.returncode == status):
        raise AssertionError((binary, command, run.returncode, run.stdout, run.stderr))
    return run


def check_sites(binary, source, sdk):
    result = invoke(binary, source, sdk, "check", "--no-cache", CUTOVER, "--json", status=1)
    rows = sorted(json.loads(result.stdout)["errors"], key=lambda row: row["line"])
    if [(r["code"], r["line"]) for r in rows] != [("E123", line) for line in CLEANUPS]:
        raise AssertionError(rows)
    traces = [row["timeline"] for row in rows]
    if not (all(trace[-1]["kind"] == "deferred_cleanup" for trace in traces)):
        raise AssertionError(traces)
    edits = [row["suggest"] for row in rows if "suggest" in row]
    stderr = invoke(binary, source, sdk, "check", "--no-cache", CUTOVER, status=1).stderr
    if not (all((f"help: use `{name}`".encode() in stderr) == any(edit["s"] == name for edit in edits)
               for name in REPAIRS)):
        raise AssertionError((binary, edits, stderr))
    return edits, traces


def check_imports(binary, source, sdk, edits, traces):
    vec_edits = edits[len(BUFFER_REPAIRS):]
    path = sdk / "str.qq"
    original = path.read_bytes()
    helper = sdk / "_scope_word.qq"
    helper.write_text("word() uint: 1\n", encoding="utf-8")
    names = sdk / "_scope_names.qq"
    names.write_text("push() uint: 2\nfree(p *byte) { _=p }\n", encoding="utf-8")
    try:
        for statement, expected in (
            ("import std/_scope_word: word", edits),
            ("pub import std/_scope_word: word", edits),
            ("import std/_scope_names: push", vec_edits),
            ("import std/_scope_names: free", vec_edits),
            ("import std/_scope_word.*", vec_edits),
        ):
            path.write_bytes(statement.encode() + b"\n" + original)
            actual = check_sites(binary, source, sdk)
            if actual != (expected, traces):
                raise AssertionError((binary, statement, actual))
    finally:
        path.write_bytes(original)
        helper.unlink()
        names.unlink()


def check_helpers(binary, source, sdk, edits, traces):
    # Only the empty buffer and vector skip both allocation and its overflow path.
    allocating = set(REPAIRS) - {"empty.take()", "spare.take()"}
    for module, prefix, affected in (
        ("vec", b"Vec<T>._zero_from(", {"zeros.take()"}),
        ("vec", b"Vec<T>.extend_slice(", {"items.take()"}),
        ("vec", b"Vec<T>.push(", {"items.take()"}),
        ("vec", b"pkg oom(", allocating),
        ("_core_unsafe", b"pkg storage<T>(", allocating),
    ):
        path = sdk / f"{module}.qq"
        original = path.read_bytes()
        if original.count(prefix) != 1:
            raise AssertionError(prefix)
        try:
            path.write_bytes(original.replace(prefix, prefix + b" "))
            expected = [edit for edit in edits if edit["s"] not in affected]
            actual = check_sites(binary, source, sdk)
            if actual != (expected, traces):
                raise AssertionError((binary, prefix, actual))
        finally:
            path.write_bytes(original)


def check_repairs(binary, source, sdk, changed, unrelated):
    source.write_bytes(SOURCE)
    edits, traces = check_sites(binary, source, sdk)
    if not (tuple(edit["s"] for edit in edits) == REPAIRS):
        raise AssertionError((binary, edits))
    if not (check_sites(binary, source, unrelated) == (edits, traces)):
        raise AssertionError
    check_imports(binary, source, unrelated, edits, traces)
    check_helpers(binary, source, unrelated, edits, traces)
    if not (check_sites(binary, source, changed) == ([], traces)):
        raise AssertionError((binary, "changed helper still suggests a transfer"))
    invoke(binary, source, sdk, "check", "--no-cache", CUTOVER, "--fix", status=1)
    if not (source.read_bytes() == SOURCE):
        raise AssertionError
    repaired = SOURCE
    for edit in reversed(edits):
        start, end = edit["p"]
        if not (repaired[start:end] + b".take()" == edit["s"].encode()):
            raise AssertionError(edit)
        repaired = repaired[:start] + edit["s"].encode() + repaired[end:]
    source.write_bytes(repaired)
    for flags in ((), (CUTOVER,)):
        invoke(binary, source, sdk, "check", "--no-cache", *flags)
    invoke(binary, source, sdk, "run", "-t", "interp")


def check_ordinary(binary, source, sdk, changed):
    source.write_bytes(SOURCE)
    certified, _ = check_sites(binary, source, sdk)
    ordinary = []
    for loaded, expected in ((sdk, certified), (changed, [])):
        run = invoke(binary, source, loaded, "check", "--no-cache", "--json", status=1)
        rows = json.loads(run.stdout)["errors"]
        moves = [row for row in rows if row.get("origin", {}).get("reason") == "cleanup scheduled here"]
        if not ([(row["code"], row["line"], row["origin"]["line"]) for row in moves] == [
            ("E123", line + 1, line) for line in CLEANUPS
        ]):
            raise AssertionError(rows)
        if not ([row["suggest"] for row in moves if "suggest" in row] == expected):
            raise AssertionError((binary, loaded, rows))
        if not (all("suggest" not in row for row in rows if row not in moves)):
            raise AssertionError(rows)
        if not ordinary:
            ordinary = [row["timeline"] for row in moves]
        else:
            if not ([row["timeline"] for row in moves] == ordinary):
                raise AssertionError(rows)
        rendered = invoke(binary, source, loaded, "check", "--no-cache", status=1).stderr
        for repair in REPAIRS:
            count = rendered.count(f"help: use `{repair}`".encode())
            if not (count == sum(edit["s"] == repair for edit in expected)):
                raise AssertionError(rendered)
    invoke(binary, source, sdk, "check", "--no-cache", "--fix", status=1)
    if not (source.read_bytes() == SOURCE):
        raise AssertionError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--qqc", type=Path, required=True)
    args = parser.parse_args()
    sdk = ROOT / "std"
    with TemporaryDirectory(prefix="qq-take-sdk-", dir=Path.cwd()) as directory:
        root = Path(directory)
        changed, unrelated = root / "changed", root / "unrelated"
        for copy in (changed, unrelated):
            shutil.copytree(sdk, copy)
        path = changed / "_core_unsafe.qq"
        contents = path.read_text(encoding="utf-8")
        before = "pkg clear<T>(slot **T): *slot=empty<T>()"
        if not (contents.count(before) == 1):
            raise AssertionError
        after = "pkg clear<T>(slot **T) { *slot=empty<T>(); assert(true) }"
        path.write_text(contents.replace(before, after), encoding="utf-8")
        path = unrelated / "_core_unsafe.qq"
        with path.open("a", encoding="utf-8") as output:
            output.write("\npkg _diagnostic_control() uint: 19\n")
        for binary in (args.qqc, args.qq):
            check_repairs(binary.resolve(), root / "owner.qq", sdk, changed, unrelated)
            check_ordinary(binary.resolve(), root / "owner.qq", sdk, changed)
    print("deferred owner transfer suggestions passed with both compilers")


if __name__ == "__main__":
    main()
