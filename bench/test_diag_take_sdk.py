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


def check_fixes(data, original, edits):
    rows = [r for r in data["errors"] if r.get("validated")]
    fixes = []
    for edit in edits:
        start, end = edit["p"]
        fixes.append(dict(line=original[:start].count(b"\n") + 1, p=edit["p"],
                          old=original[start:end].decode(), new=edit["s"]))
    if [r.get("fix") for r in rows] != fixes or any("suggest" in r for r in rows):
        raise AssertionError(rows)


def check_validated(binary, source, sdk, changed, stage0):
    original = """import std/str
finish(b str.Buf) uses alloc:
 assert(b.as_str()=="héllo")
 b.close()
main() uses alloc:
 greeting=str.buf_from("héllo")
 defer greeting.close()
 finish(greeting)
""".replace("\n", "\r\n").encode()
    start = original.rindex(b"greeting")
    edit = {"p": [start, start + len("greeting")], "s": "greeting.take()"}
    expected = original.replace(b"finish(greeting)", b"finish(greeting.take())")
    broken = original + b"bad() uses alloc:\r\n x=str.buf_new()\r\n x.close()\r\n x.close()\r\n"
    for flags in ((), ("--no-cache", CUTOVER)):
        def check(*args, status=1, loaded=sdk):
            result = invoke(binary, source, loaded, "check", "--json", *flags, *args, status=status)
            log = b"Safety CFG shadow passed\n" if stage0 and "--safety-cfg-shadow" in args else b""
            if result.stderr != log:
                raise AssertionError(result.stderr)
            return json.loads(result.stdout)

        source.write_bytes(original)
        data = check()
        if check("--dry-run") != data:
            raise AssertionError(data)
        if not flags:
            shadow = check("--safety-cfg-shadow")
            if not shadow.pop("safety_cfg_shadow")["ok"] or shadow != data:
                raise AssertionError((data, shadow))
        check_fixes(data, original, [edit])
        preview = check("--fix", "--dry-run")
        if preview.get("edits") != [dict(edit, file=source.name, validated=True)] or source.read_bytes() != original:
            raise AssertionError(preview)
        rejected = check("--fix", "--atomic", loaded=changed)
        if any(row.get("validated") for row in rejected["errors"]) or source.read_bytes() != original:
            raise AssertionError(rejected)
        result = check("--fix", "--atomic", status=0)
        if result.get("fixed") != 1 or result.get("validated") is not True or source.read_bytes() != expected:
            raise AssertionError(result)
        invoke(binary, source, sdk, "run", "-t", "interp")
        source.write_bytes(broken)
        blocked = check("--fix", "--dry-run")
        rows = blocked["errors"]
        if "edits" in blocked or not any(row.get("suggest") == edit for row in rows):
            raise AssertionError(blocked)
        if any(row.get("validated") for row in rows) or source.read_bytes() != broken:
            raise AssertionError(blocked)

        for stop, count in ((b"reserved()", 4), (b"zeroed()", 5)):
            group = SOURCE.split(stop)[0]
            source.write_bytes(group)
            data = check("--fix", "--dry-run")
            edits = data.get("edits", [])
            if len(edits) != (4 if count == 4 else 0) or source.read_bytes() != group:
                raise AssertionError(data)
            if any(edit.get("validated") is not True for edit in edits):
                raise AssertionError(edits)
            if sum(row.get("validated", False) for row in data["errors"]) != len(edits):
                raise AssertionError(data)

    # A valid first group must stay on disk unchanged when the second fails.
    alpha, beta = (source.parent / name / "app.qq" for name in ("alpha", "beta"))
    for path in (alpha, beta):
        path.parent.mkdir()
        (path.parent / "qq.toml").write_text(f'name = "{path.parent.name}"\nentry = "app.qq"\n', encoding="utf-8")
    alpha.write_bytes(original)
    beta.write_bytes(broken)
    failed = invoke(binary, beta, sdk, "check", "--json", "--fix", "--atomic", alpha, status=1)
    data = json.loads(failed.stdout)
    if data.get("fixed") or "validated" in data or alpha.read_bytes() != original or beta.read_bytes() != broken:
        raise AssertionError(data)
    if {(beta.parent / row["file"]).resolve() for row in data["errors"]} != {alpha, beta}:
        raise AssertionError(data)


def check_local_edits(binary, source, sdk, original, expected, edits, code):
    source.write_bytes(expected)
    invoke(binary, source, sdk, "check", "--json")
    for flags in ((), ("--safety-cfg-shadow",), ("--no-cache", CUTOVER)):
        source.write_bytes(original)
        run = invoke(binary, source, sdk, "check", "--json", *flags, status=1)
        data = json.loads(run.stdout)
        rows = [row for row in data["errors"] if row["code"] == code and row.get("validated")]
        if "edits" in data or "fixed" in data or len(rows) != len(edits):
            raise AssertionError(data)
        check_fixes(data, original, edits)
        if not flags:
            human = invoke(binary, source, sdk, "check", status=1)
            lines = [s for s in human.stderr.splitlines() if s.startswith(b"fix (line ")]
            starts = [f"fix (line {r['fix']['line']}, byte {r['fix']['p'][0]}): replace ".encode() for r in rows]
            if len(lines) != len(starts) or any(not line.startswith(start) for line, start in zip(lines, starts)):
                raise AssertionError((lines, starts))
        invoke(binary, source, sdk, "check", "--fix", "--json", *flags, status=1)
        if source.read_bytes() != original:
            raise AssertionError(source.read_bytes())
        preview = invoke(binary, source, sdk, "check", "--json", *flags, "--fix", "--dry-run", status=1)
        reverse = [dict(edit, file=source.name, validated=True) for edit in reversed(edits)]
        if json.loads(preview.stdout).get("edits") != reverse or source.read_bytes() != original:
            raise AssertionError(preview.stdout)
        check_fixes(json.loads(preview.stdout), original, edits)
        dry = invoke(binary, source, sdk, "check", *flags, "--fix", "--dry-run", status=1)
        lines = [original[:edit["p"][0]].count(b"\n") + 1 for edit in edits]
        if any(f"{source.name}:{n}: ".encode() not in dry.stdout for n in lines) or source.read_bytes() != original:
            raise AssertionError((dry.stdout, dry.stderr))
        after = invoke(binary, source, sdk, "check", *flags, "--fix", "--atomic", "--json")
        data = json.loads(after.stdout)
        if data.get("fixed") != len(edits) or data.get("validated") is not True or source.read_bytes() != expected:
            raise AssertionError((after.stdout, source.read_bytes()))
        invoke(binary, source, sdk, "run", "-t", "interp")


def reject_edits(binary, source, sdk, raw, code=None, count=None):
    source.write_bytes(raw)
    for flags in ((), ("--fix",), ("--fix", "--dry-run"), ("--fix", "--atomic")):
        run = invoke(binary, source, sdk, "check", "--json", *flags, status=1)
        data = json.loads(run.stdout)
        matches = sum(row["code"] == code for row in data["errors"])
        if code and (not matches or (count is not None and count != matches)):
            raise AssertionError((raw, data))
        proposed = any({"suggest", "fix", "validated"} & row.keys() for row in data["errors"])
        if data.get("fixed") or "edits" in data or proposed:
            raise AssertionError((raw, data))
        if source.read_bytes() != raw:
            raise AssertionError(source.read_bytes())


def check_borrow(binary, source, sdk):
    head = b"read(p const *uint) uint: *p\r\nmain():\r\n n=19 // caf\xc3\xa9\r\n"
    call = b" assert(read(n)==19)\r\n"
    original = head + call
    start = original.index(b"(n)") + 1
    edits = [{"p": [start, start + 1], "s": "&n"}]
    expected = original.replace(b"(n)", b"(&n)")
    check_local_edits(binary, source, sdk, original, expected, edits, "E116")

    # Restrict edits to a complete, checked group of read-only arguments.
    address = b"address(p const *uint) uint uses mem: p as uint\n"
    for code in (
        head.replace(b"const ", b"") + call, head + call * 5, original + b" bad bool=n\r\n",
        address + b"probe(n uint) uint uses mem: address(n)\n",
        address + b"probe(n uint) uint: trust { address(n) }\n",
        address + b"_probe(n uint) uint: address(n)\n",
        address + b"probe() uint: trust { f=|n uint| address(n); f(1) }\n",
        b"read(p const *uint) uint: *p\npkg probe(n uint) uint: read(n)\n",
        b"probe(n uint) uint: _address(n)\n_address(p const *uint) uint: p as uint\n",
        b"twice(x uint) uint: x+x\nprobe(n uint) uint uses mem:\n f=|p const *uint| twice(p)\n f(&n)\n",
    ):
        reject_edits(binary, source, sdk, code, "E116")

    head = b"twice(x uint) uint: x+x\ncheck(x const *uint) uint: twice(x)\n"
    original = head + b"main():\n n=11\n p=&n\n assert(twice(p)==check(p))\n"
    arg = original.index(b"twice(x)") + 6
    ptr = original.index(b"twice(p)") + 6
    edits = [{"p": [arg, arg + 1], "s": "*x"}, {"p": [ptr, ptr + 1], "s": "*p"}]
    expected = original.replace(b"twice(x)", b"twice(*x)").replace(b"twice(p)", b"twice(*p)")
    check_local_edits(binary, source, sdk, original, expected, edits, "E116")


def check_length(binary, source, sdk):
    original = """import std/str
import std/vec
size() uint uses alloc:
 use b=str.buf_from("abc")
 view=b.as_str()
 b.push("!") // café
 return view.len
count() uint uses alloc:
 use ids=vec.new<uint>()
 ids.push(8)
 v=ids.as_slice()
 ids.push(42)
 v.len
main() uses alloc:
 assert(size()==3&&count()==1)
""".replace("\n", "\r\n").encode()
    expected = original
    edits = []
    for push, read in ((b'b.push("!")', b"view.len"), (b"ids.push(42)", b"v.len")):
        start = original.index(push)
        stop = original.index(read) + len(read)
        old = original[start:stop]
        new = b"saved_len uint=" + read + b"\r\n " + old[:-len(read)] + b"saved_len"
        edits.append({"p": [start, stop], "s": new.decode()})
        expected = expected.replace(old, new)
    check_local_edits(binary, source, sdk, original, expected, edits, "E130")

    # A separate failed check must suppress the length edits as a group.
    broken = original + b"bad() uses alloc:\r\n b=str.buf_new()\r\n b.close()\r\n b.close()\r\n"
    reject_edits(binary, source, sdk, broken, "E130", count=2)
    # Each editor action may be applied separately before the next check.
    for first, left in (edits, edits[::-1]):
        a, b = first["p"]
        partial = original[:a] + first["s"].encode() + original[b:]
        start, end = left["p"]
        stop = partial.index(original[start:end]) + end - start
        line = partial[:stop].count(b"\n") + 1
        new = left["s"].encode()
        want = expected.replace(new, new.replace(b"saved_len", f"saved_len{line}".encode()))
        source.write_bytes(partial)
        result = invoke(binary, source, sdk, "check", "--json", "--fix", "--atomic")
        if json.loads(result.stdout).get("fixed") != 1 or source.read_bytes() != want:
            raise AssertionError((result.stdout, source.read_bytes()))

    for tail in (' b.push("!")\n view[0] as uint', ' b.push("!")\n _=view.len\n view.len',
                 ' b.push("!"); view.len', ' b.push(view)\n view.len', ' b.close()\n view.len',
                 ' saved_len8=1\n _=saved_len8\n b.push("!")\n view.len'):
        raw = ('import std/str\nsize() uint uses alloc:\n use b=str.buf_from("abc")\n view=b.as_str()\n'
               + tail + '\n').encode()
        reject_edits(binary, source, sdk, raw)

    # Length and transfer edits share a single budget and recheck.
    sizes = original[original.index(b"size()"):].replace(b"str.", b"text.").replace(b"vec.", b"arr.")
    for stop, count in ((b"buffered()", 4), (b"fresh()", 0)):
        raw = SOURCE.split(stop)[0] + sizes
        source.write_bytes(raw)
        result = invoke(binary, source, sdk, "check", "--json", "--fix", "--dry-run", status=1)
        data = json.loads(result.stdout)
        if len(data.get("edits", [])) != count or source.read_bytes() != raw:
            raise AssertionError(data)
        if sum(row.get("validated", False) for row in data["errors"]) != count:
            raise AssertionError(data)


def check_view(binary, source, sdk):
    raw = """import std/str as text
import std/vec
read() uint uses alloc:
 s str = text.buf_from("hé") // keep this
 name str=text.buf_from("abc").as_str()
 s.len+name.len
make() uint uses alloc:
 xs const []uint=vec.zeros<uint>(4)
 xs.len
inspect() uint uses alloc:
 msg=text.buf_from("hello").as_str()
 msg.len
main() uses alloc:
 assert(read()==6&&make()==4&&inspect()==5)
""".replace("\n", "\r\n").encode()
    edits = []
    fixed = raw
    for lhs in (b"s str = ", b"name str=", b"xs const []uint=", b"msg="):
        start = raw.index(lhs)
        stop = raw.index(b")", start) + 1
        owner = raw[start + len(lhs):stop]
        name = lhs.split(b"=")[0].split()[0] + b"_owner"
        replacement = b"use " + name + b"=" + owner + b"\r\n " + lhs + name
        edits.append({"p": [start, stop], "s": replacement.decode()})
        fixed = fixed.replace(raw[start:stop], replacement)
    check_local_edits(binary, source, sdk, raw, fixed, edits, "E122")

    # A single editor edit must leave the other suggestions available on the next check.
    first = edits[0]
    a, b = first["p"]
    source.write_bytes(raw[:a] + first["s"].encode() + raw[b:])
    result = invoke(binary, source, sdk, "check", "--json", "--fix", "--atomic")
    if json.loads(result.stdout).get("fixed") != 3 or source.read_bytes() != fixed:
        raise AssertionError((result.stdout, source.read_bytes()))

    decl = ' s str=str.buf_from("a")\n'
    head = "f() uint uses alloc:\n"
    for body in ('escape() str uses alloc: str.buf_from("a")\n',
                 head + ' s_owner5=1\n _=s_owner5\n' + decl + ' s.len\n',
                 head + ' s str=""\n s=str.buf_from("a")\n s.len\n',
                 head + ' s str=str.buf_from(\n  "a")\n s.len\n',
                 head + ' s str=factory()\n s.len\nfactory() str.Buf uses alloc: str.buf_from("a")\n',
                 head + decl + ' x=str.buf_new()\n x.close()\n x.close()\n s.len\n'):
        code = ("import std/str\n" + body).encode()
        reject_edits(binary, source, sdk, code, "E122")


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
        check_view(args.qq.resolve(), root / "owner.qq", sdk)
        for binary in (args.qqc, args.qq):
            folder = root / ("stage0" if binary == args.qqc else "selfhost")
            folder.mkdir()
            check_validated(binary.resolve(), folder / "owner.qq", sdk, changed, binary == args.qqc)
            check_borrow(binary.resolve(), root / "owner.qq", sdk)
            check_length(binary.resolve(), root / "owner.qq", sdk)
            check_repairs(binary.resolve(), root / "owner.qq", sdk, changed, unrelated)
            check_ordinary(binary.resolve(), root / "owner.qq", sdk, changed)
    print("deferred owner transfer suggestions passed with both compilers")


if __name__ == "__main__":
    main()
