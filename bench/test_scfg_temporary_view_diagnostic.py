#!/usr/bin/env python3
"""Report a saved temporary view once at its owner expression."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from safety_cfg_cutover import ROOT, check_report


HINT = "cannot keep a view of a temporary owner (bind the owner first)"
FORMAT = 'probe(a,b str) uses alloc:\n s str=f"{a}{b}"\n'


def cases():
    yield "cleanup", FORMAT, [(2, 8, (2, 2))]
    yield "reads", FORMAT + ' _=s.len\n _=s.len\n', [(2, 8, (2, 2))]
    yield "branch", FORMAT.replace("a,b str", "a,b str, flag bool") + ' if flag: _=s.len\n _=s.len\n', [(2, 8, (2, 2))]
    yield "copy", FORMAT + ' other=s\n _=other.len\n', [(2, 8, (2, 2))]
    same_line = 'probe(a,b str) uses alloc { left str=f"{a}{b}"; right str=f"{b}{a}"; _=left.len+right.len }\n'
    yield "same_line", same_line, [(1, 38, (1, 29)), (1, 59, (1, 49))]
    yield "buffer", 'import std/str\nprobe() uses alloc:\n s str=str.buf_new()\n _=s.len\n', [(3, 8, (3, 2))]
    vector = 'import std/vec\nprobe() uses alloc:\n s const []uint=vec.new<uint>()\n _=s.len\n'
    yield "vector", vector, [(3, 17, (3, 2))]
    yield "named_owner", 'probe(a,b str) uses alloc:\n owner=f"{a}{b}"\n s str=owner\n _=s.len\n', []

    prefix = """import std/str
struct V: s str
enum E: Data(str)
size(v E) uint: match v { E.Data(s): s.len }
unwrap(v V) str: v.s
struct Pair: l str, r str
struct Holder: owner str.Buf
make_holder() Holder uses alloc: Holder{make()}
struct Pointer: text const *str.Buf, other str.Buf
make() str.Buf uses alloc: str.buf_from("ok")
wrap(buf const *str.Buf) Pointer uses alloc: Pointer{buf,make()}
use_s(s str) uint: s.len
identity(s str) str: s
use_v(v V) uint: v.s.len
use_sl(xs const []str) uint: xs[0].len
use_t(t (str,uint)) uint:
 s,n=t
 s.len+n
fallible() str!bad: fail bad
probe(x uint, opt ?str) uses alloc:
"""
    line = prefix.count("\n") + 1
    binding = (line, 2)
    for name, body, col in [
        ("if_arm", '_=use_s(if x==0: "zero" else: make())', 32),
        ("match_arm", '_=use_s(match x { 0: "zero", _: make() })', 34),
        ("catch_arm", "_=use_s(fallible() catch _: make())", 30),
        ("field", "_=use_v(V{s=make()})", 14),
        ("element", "_=use_t((make(),1))", 11),
        ("fallback", "_=use_sl([opt ?? make()])", 12),
        ("array_arm", '_=use_sl([if x==0: "zero" else: make()])', 34),
        ("nested", '_=use_v(V{s=if x==0: "zero" else: make()})', 36),
        ("cast", "_=use_v(V{s=(opt ?? make()) as str})", 15),
    ]:
        yield name, prefix + " " + body + "\n", [(line, col, None)]
    # Where ordinary checking also names the enclosing literal, record its columns separately.
    saved_fields = prefix + " p=Pair{make(),make()}\n _=p.l.len\n _=p.r.len\n"
    yield "saved_fields", saved_fields, [(line, 9, binding), (line, 16, binding)], [4, 9, 16]
    yield "saved_array", prefix + " a str[1]=[make()]\n _=a[0].len\n _=a[0].len\n", [(line, 12, binding)], [11, 12]
    yield "saved_arm", prefix + ' s str=if x==0: "zero" else: make()\n _=s.len\n _=s.len\n', [(line, 30, binding)]
    yield "projected", prefix + ' s str=match x {0:make_holder().owner,_:"x"}\n _=s.len\n', [(line, 19, binding)]
    arms = " s str=match x {\n  0: make(),\n  _: make()\n }\n _=s.len\n _=s.len\n"
    yield "saved_match", prefix + arms, [(line + 1, 6, binding), (line + 2, 6, binding)]
    yield "saved_catch", prefix + " s str=fallible() catch _: make()\n _=s.len\n", [(line, 28, binding)]
    nested = ' s str=if x==0: (if x==1: make() else: "x") else: make()\n _=s.len\n'
    yield "saved_fallback", prefix + " s str=opt ?? make()\n _=s.len\n", [(line, 8, binding)]
    yield "forwarded_fallback", prefix + " s=identity(opt ?? make())\n _=s.len\n", [(line, 13, binding)], [4, 13]
    yield "saved_nested", prefix + nested, [(line, 27, binding), (line, 51, binding)]
    yield "forwarded", prefix + ' p=identity(if x==0: "z" else: make())\n _=p.len\n', [(line, 32, binding)]
    deferred = prefix + ' defer:\n  v=V{make()}\n  _=v.s.len\n if x==0: return\n'
    yield "deferred", deferred, [(line + 1, 7, (line + 1, 3))], [5, 7]
    body = prefix + ' _=if x==0: "zero" else: make()\n _=match x {0:"zero",_:make()}\n _=fallible() catch _: make()\n'
    yield "discard", body, []
    yield "discard_field", prefix + ' _=if x==0: V{"zero"} else: V{make()}\n', [(line, 31, None)]
    yield "fallback_field", prefix + " _=use_s(unwrap(V{s=opt ?? make()}))\n", [(line, 21, None)], [21, 17]
    yield "enum_read", prefix + " _=size(E.Data(opt ?? make()))\n", []
    yield "enum_save", prefix + " v=E.Data(opt ?? make())\n _=size(v)\n", [(line, 11, binding)], [4]
    yield "direct_reads", prefix + " _=use_s(make())+use_s(opt ?? make())+use_sl([make(),make()])\n", []
    yield "named_fields", prefix + ' b=make()\n _=use_v(V{s=wrap(&b).text})+use_s(if x==0: "x" else: b)\n', []
    yield "condition", prefix + ' _=use_v(V{s=if use_s(opt ?? make())==0: "a" else: "b"})\n', []


def run_pair(pair, path, fmt, cutover):
    flags = ["--safety-cfg-cutover"] if cutover else []
    return [subprocess.run([binary, "check", "--no-cache", fmt, *flags, path.name], cwd=path.parent,
                              env={**os.environ, "QQ_STD": str(ROOT / "std")}, capture_output=True, timeout=30)
               for binary in pair]


def check(pair, path, fmt, cutover):
    a, b = run_pair(pair, path, fmt, cutover)
    expected = a.stdout
    # Selfhost rechecks these two owner bindings. Keep the full byte comparison.
    edits = {
        "buffer": ([36, 55], "use s_owner=str.buf_new()\n s str=s_owner"),
        "vector": ([36, 66], "use s_owner=vec.new<uint>()\n s const []uint=s_owner"),
    }
    if fmt == "--json" and path.stem in edits:
        report = json.loads(a.stdout)
        row, = report["errors"]
        span, replacement = edits[path.stem]
        binding = row.pop("binding", None)
        row["validated"] = True
        if cutover:
            row["binding"] = binding
        old = path.read_bytes()[span[0]:span[1]].decode()
        row["fix"] = dict(line=3, p=span, old=old, new=replacement)
        expected = json.dumps(report, separators=(",", ":")).encode() + b"\n"
    if (a.returncode, expected, a.stderr) != (b.returncode, b.stdout, b.stderr):
        raise AssertionError((a, b))
    if a.stderr:
        raise AssertionError(a.stderr)
    return a


def check_mixed(pair, folder):
    # A field selection should only report a mutation of that field's owner.
    path = Path(folder) / "mixed.qq"
    path.write_text("""import std/str
struct Trio: l str, r str, t str
make() str.Buf uses alloc: str.buf_from("x")
probe() uses alloc:
 a=make()
 b=make()
 p=Trio{a,b,make()}
 a.clear()
 _=p.t.len+p.r.len+p.l.len
 b.clear()
 _=p.t.len+p.r.len+p.t.len+p.l.len+p.r.len
""", encoding="utf-8")

    def at(line, col):
        return dict(file=path.name, line=line, col=col)

    for cutover in (False, True):
        a, b = run_pair(pair, path, "--json", cutover)
        data = json.loads(a.stdout)
        # E130 uses a different JSON key order in the two compilers.
        if a.returncode != 1 or b.returncode != 1 or a.stderr or b.stderr or data != json.loads(b.stdout):
            raise AssertionError((a, b))
        if cutover:
            check_report(data, a.returncode, require_solver_work=True)
        errors = data.get("errors", [])
        sites = [(d["code"], d["line"], d["col"]) for d in errors]
        owners = [13] if cutover else [4, 13]
        named = [(9, 20), (11, 12), (11, 28), (11, 36)]
        reads = named if cutover else [(9, 4), (9, 12), (9, 20), (11, 4), (11, 12), (11, 20), (11, 28), (11, 36)]
        expected = [("E122", 7, col) for col in owners] + [("E130", *site) for site in reads]
        if data["ok"] or sites != expected:
            raise AssertionError((cutover, errors))
        if cutover:
            if errors[0].get("binding") != at(7, 2):
                raise AssertionError(errors[0])
            for row, site, binding, change in zip(errors[1:], named, [9, 11, 9, 11], [8, 10, 8, 10]):
                if row.get("binding") != at(7, binding) or row.get("mutation") != at(change, 2):
                    raise AssertionError(row)
                if row["timeline"][-1] != dict(kind="conflict_op", **at(*site)):
                    raise AssertionError(row)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    pair = args.stage0.resolve(), args.selfhost.resolve()
    if pair[0].samefile(pair[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")

    count = 0
    with tempfile.TemporaryDirectory(prefix="qq-temporary-view-") as folder:
        check_mixed(pair, folder)
        count += 1
        for name, text, sites, *ordinary in cases():
            path = Path(folder) / (name + ".qq")
            path.write_text(text, encoding="utf-8")
            for cutover in (False, True):
                result = check(pair, path, "--json", cutover)
                data = json.loads(result.stdout)
                if cutover:
                    check_report(data, result.returncode, require_solver_work=True)
                if (result.returncode, data["ok"]) != (int(bool(sites)), not sites):
                    raise AssertionError((name, data))
                expected = []
                positions = sites if cutover or not ordinary else [(sites[0][0], col, None) for col in ordinary[0]]
                for line, col, binding in positions:
                    row = dict(level="error", code="E122", file=path.name, line=line, col=col, msg=HINT)
                    if cutover and binding is not None:
                        row["binding"] = dict(file=path.name, line=binding[0], col=binding[1])
                    expected.append(row)
                if data.get("errors", []) != expected:
                    raise AssertionError((name, cutover, data.get("errors")))
            if name in ("same_line", "saved_match"):
                compact = check(pair, path, "--compact", True)
                if compact.returncode != 1:
                    raise AssertionError(compact)
                locations = [line.strip().split(" E122 ", 1)[0] for line in compact.stdout.decode().splitlines()
                             if " E122 " in line]
                wanted = [f"{ln}:{col}" for ln, col, _ in sites]
                if locations != wanted or compact.stdout.count(HINT.encode()) != len(sites):
                    raise AssertionError(compact.stdout)
            count += 1
    print(f"Temporary view diagnostics passed {count}/{count} paired ordinary and cutover cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
