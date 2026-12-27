#!/usr/bin/env python3
"""Keep one actionable error for an inferred move from a const place."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
CONST_COPY = "cannot copy mutable pointer or slice out of 'const' target"
CONST_MOVE = "cannot move an owning value out of 'const' storage. For read-only access, borrow it with '&'"
LEGACY_MOVE = "cannot move owning value out of indexed/dereferenced place; borrow with '&' instead"
SCFG_MOVE = "cannot move owning value out of indexed/dereferenced place. Borrow with '&' instead"
CONST_BUF_MOVE = "cannot move 'str.Buf' from 'const' storage. Borrow with '.as_str()' and keep the owner alive"
FIELD_MOVE = ("cannot move owning field out of struct. Keep the value in a separate local "
              "or use '.take()' on the field or its owning members where available")
FIELD = """import std/str
import std/io
struct Entry: key str.Buf
_get(p const *Entry) uint:
 dname=p.key
 dname.len
main() uint uses alloc io:
 entry=Entry{key=str.buf_from("hi")}
 io.println(f"{_get(&entry)}")
 0
"""
USER_BUF = """struct Buf: ptr *byte, len,cap uint
Buf.close(): _=len
"""
INDEX = """import std/vec
import std/str
import std/io

struct Entry:
    key str.Buf

_inspect(entries const []Entry) uint:
    total uint = 0
    for i in 0..entries.len:
        e = entries[i]
        total += e.key.len
    total

main() uint uses io alloc:
    xs = vec.new<Entry>()
    it Entry = {key: str.buf_from("hi")}
    xs.push(it)
    io.println(f"{_inspect(xs.as_const_slice())}")
    0
"""
DEREF = """import std/str
import std/io
struct Entry: key str.Buf
_get(p const *Entry) uint:
 e = *p
 e.key.len
main() uint uses alloc io:
 e=Entry{key=str.buf_from("hi")}
 io.println(f"{_get(&e)}")
 0
"""


def cases():
    for name, source, site, place in (("index", INDEX, (11, 13), "entries[i]"),
                                       ("deref", DEREF, (5, 6), "*p")):
        err = [("E114", *site, CONST_MOVE)]
        yield name, source, err, err, [("E123", *site)], None
        yield name + "_borrow", source.replace("= " + place, "= &" + place), [], [], [], "2"

    buf = [("E114", 5, 8, CONST_BUF_MOVE)]
    yield "buf_field", FIELD, buf, buf, [("E123", 5, 8, FIELD_MOVE)], None
    yield "buf_field_view", FIELD.replace("p.key", "p.key.as_str()"), [], [], [], "2"

    from_vec = """import std/vec
import std/str
import std/io

struct Dep:
    name str.Buf

main() uint uses io alloc:
    deps = vec.new<Dep>()
    deps.push({name: str.buf_from("http")})
    dname = deps.ref(0).name
    io.println(dname)
    0
"""
    err = [("E114", 11, 13, CONST_BUF_MOVE)]
    yield "vec_const_field", from_vec, err, err, [("E123", 11, 13, FIELD_MOVE)], None
    view = from_vec.replace("deps.ref(0).name", "deps.ref(0).name.as_str()")
    yield "vec_const_field_view", view, [], [], [], "http"

    same_line = """import std/str
struct Entry: key str.Buf
f(p const *Entry,q *Entry) uint uses alloc { a=p.key; b=q.key; a.len+b.len }
"""
    err = [("E114", 3, 48, CONST_BUF_MOVE)]
    sites = [("E123", 3, 48, FIELD_MOVE), ("E123", 3, 57, FIELD_MOVE)]
    yield "same_line", same_line, err + sites[1:], err, sites, None

    explicit = FIELD.replace("dname=p.key", "dname str.Buf = p.key")
    copy = [("E114", 5, 18, CONST_COPY)]
    yield "buf_field_explicit", explicit, copy + [("E123", 5, 18, FIELD_MOVE)], copy, [("E123", 5, 18, FIELD_MOVE)], None

    user = FIELD[:FIELD.index("main()")].replace("import std/str", 'import "./str"').replace("import std/io\n", "")
    copy = [("E114", 4, 8, CONST_COPY)]
    yield "user_buf_field", user, copy + [("E123", 4, 8, FIELD_MOVE)], copy, [("E123", 4, 8, FIELD_MOVE)], None

    mutable = INDEX.replace("entries const []Entry", "entries []Entry").replace("as_const_slice", "as_slice")
    yield "mutable", mutable, [("E123", 11, 13, LEGACY_MOVE)], [("E123", 11, 13, SCFG_MOVE)], [("E123", 11, 13)], None

    separate = """import std/str
struct Entry: key str.Buf
struct Pair: owner Entry, ptr *uint

_make(owners []Entry, ptrs const []*uint) Pair:
 Pair{owner=owners[0] ptr=ptrs[0]}
"""
    err = [("E114", 6, 27, CONST_COPY)]
    yield "separate", separate, err + [("E123", 6, 13, LEGACY_MOVE)], err, [("E123", 6, 13)], None

    stale = """import std/str
import std/vec
struct Entry: key str.Buf
_inspect() uint uses alloc:
 xs = vec.new<Entry>()
 xs.push(Entry{key=str.buf_from("x")})
 saved = xs.as_const_slice()
 xs.close()
 e = saved[0]
 e.key.len
"""
    err = [("E114", 9, 6, CONST_MOVE)]
    stale_error = ("E130", 9, 6, "use of 'saved' invalidated by mutation of 'xs'")
    yield "stale_view", stale, err + [stale_error], err, [("E130", 9, 6), ("E123", 9, 6)], None

    for name, assignment, line, col in (
        ("typed", " e Entry = xs[0]", 4, 12),
        ("reassigned", ' e = Entry{key=str.buf_from("hi")}\n e = xs[0]', 5, 6),
    ):
        source = f"import std/str\nstruct Entry: key str.Buf\n_get(xs const []Entry) uint uses alloc:\n{assignment}\n e.key.len\n"
        err = [("E114", line, col, CONST_COPY)]
        yield name, source, err + [("E123", line, col, LEGACY_MOVE)], err, [("E123", line, col)], None


def check(binary, folder, file, mode, expected, sites, env):
    flags = ["--safety-cfg-" + mode] if mode else []
    result = subprocess.run([binary, "check", "--no-cache", "--json", *flags, file],
                            cwd=folder, env=env, capture_output=True, text=True, timeout=15)
    report = json.loads(result.stdout)
    actual = [(e["code"], e["line"], e["col"], e["msg"]) for e in report.get("errors", [])]
    assert (actual, report["ok"], result.returncode) == (expected, not expected, int(bool(expected))), report
    assert all(row["file"] == file for row in report.get("errors", [])), report
    if mode == "shadow":
        shadow = report["safety_cfg_shadow"]
        assert shadow["replay_ok"] and shadow["findings_count"] == len(sites), shadow
        findings = [(e["code"], e["primary"]["line"], e["primary"]["col"]) for e in shadow["findings"]]
        assert findings == [site[:3] for site in sites], shadow
        for e, site in zip(shadow["findings"], sites, strict=True):
            assert e["primary"]["file"] == file, e
            if e["code"] == "E123":
                msg = site[3] if len(site) == 4 else SCFG_MOVE
                assert e["msg"] == msg and e["primary"] == e["origin"] == e["invalidation"], e


def run(stage0, selfhost):
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    failures = []
    count = 0
    with tempfile.TemporaryDirectory(prefix="qq-const-owner-place-") as folder:
        (Path(folder) / "str.qq").write_text(USER_BUF, encoding="utf-8")
        for name, source, legacy, cutover, sites, output in cases():
            count += 1
            file = name + ".qq"
            (Path(folder) / file).write_text(source, encoding="utf-8")
            for binary in (stage0, selfhost):
                for mode, rows in (("", legacy), ("shadow", legacy), ("cutover", cutover)):
                    try:
                        check(binary, folder, file, mode, rows, sites, env)
                    except AssertionError as error:
                        failures.append(f"{binary.name} {file} {mode or 'legacy'} {error}")
                if output is not None:
                    strict = ["--strict-borrows"] if binary == selfhost else []
                    result = subprocess.run([binary, "run", "-t", "interp", *strict, file],
                                            cwd=folder, env=env, capture_output=True, text=True, timeout=15)
                    if (result.returncode, result.stdout.strip()) != (0, output):
                        failures.append(f"{binary.name} {file} expected {output!r}, got {result}")
    if failures:
        raise SystemExit("\n".join(failures))
    print(f"PASS {count} const place cases in legacy, shadow, and cutover modes on both compilers")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if binaries[0].samefile(binaries[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    run(*binaries)
