#!/usr/bin/env python3
"""Check retained pointer fields and explicit loans in both Safety CFG solvers."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from safety_cfg_parity import ROOT, compare, run
from scfg_projection_loan_fixtures import storage_cases


def cases():
    from cases.slices import CASES

    saved = {case.name: case.code for case in CASES}
    for name in ("slice_parameter_rebind", "slice_stored_rebind"):
        yield name, False, saved[name]
    # Swapping descriptors keeps the backing loans. Taking a slot address still borrows it.
    slices = "f(a,b []uint,n uint) uint:\n"
    yield "slice_swap", False, slices + " for i..n { t=a; a=b; b=t }\n a.len+b.len\n"
    yield "slice_slot", True, slices + " p=&a\n if n>0: a=b\n (*p).len\n"
    yield "slice_backing", True, slices + " x uint[3]\n a=x[..]\n t=a; a=b; b=t\n x[0]=9\n b.len\n"
    for side in "ab":
        # A copied scalar pointer survives a pointee write. An explicit loan does not.
        for name, source in (("copy", "a"), ("borrow", "&*a")):
            for route, call in (("direct", "store"), ("branch", "if c: relay")):
                stale = name == "borrow" and side == "a"
                yield f"{route}_{name}_{side}", stale, f"""struct R: left,right *uint
store(p *R,a,b *uint): *p=R{{a,b}}
relay(p *R,a,b *uint): store(p,a,b)
f(p *R,a,b *uint,c bool) uint:
 {call}(p,{source},b)
 v=p.left
 *{side}=7
 *v
"""
        # A helper may return a pointer that lacks the direct address flag.
        yield f"rebound_{side}", side == "a", f"""struct R: left,right *uint
pass(p *R) *R: p
f(p *R,c bool,ext *uint) uint:
 a=1
 b=2
 r=R{{&a,ext}}
 if c: p=pass(&r)
 v=p.left
 {side}=7
 *v
"""
    # Matching the layout of a Buf does not make ptr a storage projection.
    for receiver in "bc":
        yield f"buffer_{receiver}", receiver == "b", f"""struct Buffer: ptr *byte, len,cap uint
Buffer.update(q *byte): ptr=q
f(b,c *Buffer,q *byte) byte:
 p=b.ptr
 {receiver}.update(q)
 *p
"""
    # Rebinding the pointer supplies a backing loan alongside the owner's lifetime.
    for module, ty, method, view in (("str", "str.Buf", "as_str", "str"),
                                     ("vec", "vec.Vec<byte>", "as_slice", "[]byte")):
        for kind, receiver, take, read in (
            ("alias", ty, "r=&a; v=r.ptr", "*v as uint"),
            ("slice", ty, "v=trust { a.ptr[..1] }", "v.len"),
            ("method", ty, f"v=a.{method}()", "v.len"),
            ("method_ref", "*" + ty, f"v=a.{method}()", "v.len"),
        ):
            for side in "ab":
                yield f"{module}_{kind}_{side}", side == "a", f"""import std/{module}
f(a,b {receiver},q *byte) uint uses alloc mem:
 a.ptr=q
 {take}
 {side}.reserve(9)
 {read}
"""
        yield f"{module}_copied_handle", False, f"""import std/{module}
f(a *{ty},q *byte) {view} uses mem:
 a.ptr=q
 r=a
 r.{method}()
"""
        yield f"{module}_fresh", False, f"""import std/{module}
f(a {ty},q *byte) uint uses alloc mem:
 a.ptr=q
 a.reserve(9)
 v=trust {{ a.ptr[..1] }}
 v.len
"""
        yield f"{module}_borrowed", False, f"""import std/{module}
f(a *{ty},q *byte) []byte uses mem:
 a.ptr=q
 trust {{ a.ptr[..a.len] }}
"""
    # A local owner can be the only source of the copied pointer's lifetime.
    for field in ("ptr", "data"):
        yield f"owner_{field}", True, f"""struct Owner: {field} *byte
Owner.close() uses alloc: trust {{ free({field}) }}
f() byte uses alloc:
 b=Owner{{trust {{ alloc(1) }}}}
 p=b.{field}
 b.close()
 *p
"""
    for field in ("left", "right"):
        # Copying the whole record preserves independent field paths.
        yield f"record_{field}", field == "left", f"""struct R: left []uint, right []uint
store(p,q *R): *p=*q
f(p,q *R) uint:
 store(p,q)
 v=p.left[..]
 q.{field}[0]=7
 v[0]
"""


def string_cases():
    fields = """import std/str
struct Pair: a,b str
read() uses alloc:
 first=str.buf_from("one")
 second=str.buf_from("two")
 pair=Pair{first.as_str(),second.as_str()}
 first.clear()
"""
    yield "live_string_sibling", fields + " _=pair.b.len\n", []
    stale = [("E130", (8, 4), (6, 12), (7, 2))]
    yield "stale_string_field", fields + " _=pair.a.len\n", stale
    yield "whole_string_record", fields + " _=pair\n", stale
    both = fields + " second.clear()\n"
    second = ("E130", (9, 4), (6, 27), (8, 2))
    yield "both_string_fields_stale", both + " _=pair.b.len\n", [second]
    yield "same_line_string_fields", both + " _=pair.b.len+pair.a.len\n", [second, ("E130", (9, 15), (6, 12), (7, 2))]
    guarded = both.replace("pair=Pair{first.as_str(),second.as_str()}",
                           'opt ?Pair=Pair{first.as_str(),""}\n other=second.as_str()')
    yield "guarded_string_field", guarded + " if p=opt: _=p.a.len+other.len\n", [
        ("E130", (10, 7), (6, 17), (8, 2)), ("E130", (10, 22), (7, 8), (9, 2))]
    nested = fields.replace("read()", "struct Outer: p Pair\nread()").replace(" first.clear()", " outer=Outer{pair}\n first.clear()")
    yield "nested_string_sibling", nested + " _=outer.p.b.len\n", []
    yield "nested_string_origin", nested + " _=outer.p.a.len\n", [("E130", (10, 4), (7, 12), (9, 2))]
    # A method or helper can change which owner supplies b while both owners still appear on the root.
    for label, definition, update in (
        ("method", "Pair.dup(): b=a", "pair.dup()"),
        ("helper", 'shift(p *Pair) { p.b=p.a; p.a="" }', "shift(&pair)"),
    ):
        text = fields.replace("read()", definition + "\nread()").replace(" first.clear()", f" {update}\n first.clear()")
        yield "string_copy_" + label, text + " _=pair.b.len\n", [("E130", (10, 4), (7, 12), (9, 2))]
    # A new literal can copy a string through a field whose owner has changed.
    moved = fields.replace("read()", "Pair.dup(): b=a\nread()").replace(
        " first.clear()", " pair.dup()\n saved=pair.b\n next=Pair{second.as_str(),saved}\n first.clear()"
    )
    yield "rebuilt_string", moved + " _=next.b.len\n", [("E130", (12, 4), (7, 12), (11, 2))]
    # Taking a receiver before the first assignment leaves a loan at generation zero.
    alias = fields.replace("read()", "Pair.ptr() *Pair: self\nPair.dup(): b=a\nread()").replace(
        " pair=Pair", " pair Pair\n p=pair.ptr()\n pair=Pair"
    ).replace(" first.clear()", " p.dup()\n first.clear()")
    yield "early_string_receiver", alias + " _=pair.b.len\n", [("E130", (11, 2), (9, 4), (10, 2)), ("E130", (13, 4), (10, 12), (12, 2))]


def prefix_cases():
    # Narrowing an incoming slice replaces the descriptor. Only its saved copy survives.
    window = """struct Window: data []uint, n uint
read_window(w *Window,other []uint,b bool) uint:
 old=w.data
 w.data=old[..1]
 n=w.data.len
"""
    for name, edit, result, column in (
        ("restore", "w.data=old", "n", 0),
        ("sibling", "w.n=8", "old.len", 0),
        ("element", "w.data[0]=9", "old[0]", 2),
        ("parent", "*w=Window{other,0}", "old.len", 2),
        ("field", "if b: w.data=other", "old.len", 8),
    ):
        expected = [("E130", (7, 2), (3, 6), (6, column))] if column else []
        yield "slice_window_" + name, window + f" {edit}\n {result}\n", expected
    yield "slice_window_input", """struct Window: data []uint
read_window(w *Window,input []uint) uint:
 w.data=input[..1]
 n=w.data.len
 w.data=input
 n
""", []
    yield "slice_window_receiver", """struct Window: data []uint
ref(w *Window) *Window: w
read_window(w *Window) uint:
 ptr=ref(w)
 old=w.data
 w.data=old[..1]
 ptr.data.len
""", [("E130", (7, 2), (4, 10), (6, 2))]
    yield "slice_window_slot", """struct Window: data []uint
read_window(w *Window) uint:
 ptr=&w.data
 old=w.data
 w.data=old[..1]
 (*ptr).len
""", [("E130", (5, 2), (4, 6), (5, 2)), ("E130", (6, 4), (3, 6), (5, 2))]
    yield "slice_window_growth", """import std/vec
struct Window: data const []uint
read_window(w *Window,v *Vec<uint>) uint uses alloc:
 w.data=v.as_const_slice()
 old=w.data
 w.data=old[..1]
 v.push(1)
 old[0]
""", [("E130", (8, 2), (4, 9), (7, 2))]

    # A wrapper's method call keeps the field written by the original receiver.
    for kind, imports, ty, suffix, edit, uses in (
        ("vec", "import std/vec\n", "Vec<uint>", ".as_slice()", "first.push(3)", " uses alloc"),
        ("buf", "import std/str\n", "str.Buf", ".as_str()", 'first.push("x")', " uses alloc"),
        ("array", "", "uint[2]", "[:]", "first=[1,2]", ""),
    ):
        relay = f"relay(p *Pair){uses}: p.edit()\n"
        if kind == "vec":
            relay += f"hop(p *Pair){uses}: relay(p)\n"
        call = "hop" if kind == "vec" else "relay"
        for field in ("first", "second"):
            source = f"""{imports}struct Pair: first,second {ty}
Pair.edit(){uses}: {edit}
{relay}read(p *Pair) uint{uses}:
 saved=p.{field}{suffix}
 {call}(p)
 saved.len
"""
            last = len(source.splitlines())
            expected = [("E130", (last, 2), (last - 2, 8), (last - 1, 2))] if field == "first" else []
            yield f"receiver_relay_{kind}_{field}", source, expected
    # Pointer fields may reach the same table even when the field slots differ.
    yield "receiver_relay_borrowed_table", """import std/vec
struct Pair: first,second *Vec<uint>
Pair.edit() uses alloc: first.push(3)
relay(p *Pair) uses alloc: p.edit()
read() uint uses alloc:
 use a=vec.new<uint>()
 use b=vec.new<uint>()
 p=Pair{&a,&b}
 p.second=p.first
 saved=p.second.as_slice()
 relay(&p)
 saved.len
""", [("E130", (12, 2), (8, 9), (11, 2))]
    # A mixed method write can also invalidate the address of a scalar field.
    yield "receiver_relay_mixed_write", """import std/vec
struct Pair: items Vec<uint>, count,spare uint
Pair.edit() uses alloc:
 items.push(3)
 count=7
relay(p *Pair) uses alloc: p.edit()
read(p *Pair) uint uses alloc:
 saved=&p.count
 relay(p)
 *saved
""", [("E130", (10, 3), (8, 8), (9, 2))]
    # A disjoint write still leaves the view tied to the local owner.
    yield "receiver_relay_escape", """import std/vec
struct Pair: first,second Vec<uint>
Pair.edit() uses alloc: first.push(3)
relay(p *Pair) uses alloc: p.edit()
read() []uint uses alloc:
 use p=Pair{vec.new<uint>(),vec.new<uint>()}
 saved=p.second.as_slice()
 relay(&p)
 saved
""", [("E130", (5, 1), (7, 8), (5, 1)), ("E122", (5, 1), (7, 8), (5, 1))]

    # A store keeps the receiver loan even if the getter may return a global view.
    yield "receiver_relay_mixed_global", """import std/vec
mut foreign uint[2]=[7,8]
struct Source: items Vec<uint>
Source.pick(flag bool) []uint uses alloc state:
 if flag: return foreign[..]
 items.as_slice()
struct Pair: out []uint, src Source
Pair.route(flag bool) uses alloc state: out=src.pick(flag)
run(flag bool) uint uses alloc state:
 items=vec.from([1,2])
 p=Pair{foreign[..],Source{items}}
 p.route(flag)
 p.src.items.push(3)
 p.out[0]
""", [("E130", (14, 2), (12, 2), (13, 2))]

    # A global-only getter has no receiver origin to transfer to the destination field.
    yield "receiver_relay_global_only", """import std/vec
mut foreign uint[2]=[7,8]
struct Source: items Vec<uint>
Source.global() []uint uses alloc state: foreign[..]
struct Pair: out []uint, src Source
Pair.route() uses alloc state: out=src.global()
run() uint uses alloc state:
 items=vec.from([1,2])
 p=Pair{foreign[..],Source{items}}
 p.route()
 p.src.items.push(3)
 p.out[0]
""", []

    # A receiver call may return an explicit argument, so its write cannot inherit the receiver field path.
    yield "receiver_relay_returned_argument", """struct Part: data uint[2]
Part.choose(other *Part) *Part: other
struct Pair: first,second Part
Pair.edit(): first.choose(&second).data=[3,4]
relay(p *Pair): p.edit()
f() uint:
 p=Pair{Part{[1,2]},Part{[3,4]}}
 v=p.second.data[:]
 relay(&p)
 v[0]
""", [("E130", (10, 2), (8, 4), (9, 2))]

    # A handler can fall through without producing a result. Its writes still affect live loans.
    catch = """get(p *uint,i uint) *uint!bad:
 i!=0 else bad
 p
run():
 for i..2:
  a=0
  b=0
"""
    discard = "  _=get(&a,i) !bad: b=1\n"
    yield "discarded_catch", catch + discard, []
    yield "discarded_catch_write", catch + "  v=&b\n" + discard + "  _=*v\n", [
        ("E130", (10, 6), (8, 5), (9, 21))]
    for side, column in (("a", 9), ("b", 21)):
        yield "catch_result_" + side, catch + f"  v=get(&a,i) !bad: &b\n  {side}=1\n  _=*v\n", [
            ("E130", (10, 6), (8, column), (9, 3))]

    # Full array slices keep their fixed extent, including zero elements.
    copy = """copy(src const []byte,dst []byte):
 if src.len>0 && dst.len>0: dst[0]=src[0]
f():
"""
    overlap = [("E132", (5, 2), None, None)]
    for name, storage, args, expected in (
        ("zero", "b byte[0]", "b[..],b[..]", []),
        ("prefix", "b byte[2]", "b[..0],b[..]", []),
        ("suffix", "b byte[2]", "b[..],b[2..]", []),
        ("overlap", "b byte[2]", "b[..1],b[..]", overlap),
        ("named", "b byte[2]; x=b[..]", "x[..1],x[1..]", []),
    ):
        yield "array_" + name, copy + f" {storage}\n copy({args})\n", expected

    # A loan at the read site remains useful when the mutating call has its own site.
    yield "same_start_slice", """import std/vec
index(v *vec.Vec<uint>) uint uses alloc:
 v.push(2)
 0
f() uint uses alloc:
 v=vec.new<uint>()
 v.push(1)
 v[..][index(&v)]
""", [("E132", (8, 2), (8, 2), (8, 8))]

    yield from storage_cases()


RETURNED_OWNERS = {
    "returned_string_selected": "a", "returned_string_constructor": "a",
    "returned_string_either_a": "a", "returned_string_either_b": "b",
}


def check_prefixes(binaries, directory, inputs):
    from cases import Case
    from safety_cfg_cutover import GateError
    from test_scfg_invocation_loans import inspect

    total = failures = 0
    for name, source, expected in inputs:
        total += 1
        case = Case(name, "temporal", "check", "err:" + expected[0][0] if expected else "pass", source)
        (Path(directory) / case.src_rel).write_text(source)
        try:
            reports = [inspect(binary, directory, case) for binary in binaries]
            for sites, _, _ in reports:
                if sites != expected:
                    raise GateError(f"got {sites} expected {expected}")
            if len(reports) > 1 and reports[0][1] != reports[1][1]:
                raise GateError("paired diagnostic mismatch")
            if owner := RETURNED_OWNERS.get(name):
                from test_scfg_named_local_view import REPAIR

                message = f"use of 'v' invalidated by mutation of '{owner}'" + REPAIR
                if [row["msg"] for row in reports[0][1]] != [message]:
                    raise GateError(f"wrong owner for {name}")
        except GateError as error:
            print("FAIL", name, error)
            failures += 1
    return total, failures


def shadow(binary, path, stale):
    result = subprocess.run([binary, "check", "--json", "--safety-cfg-shadow", path],
                            cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
                            timeout=30, text=True, capture_output=True)
    if result.returncode not in (0, 1):
        raise AssertionError((binary, result.stderr))
    data = json.loads(result.stdout)
    if data["ok"] != (result.returncode == 0):
        raise AssertionError((binary, result.returncode, data))
    if not data["ok"] and (not stale or {d["code"] for d in data["errors"]} != {"E130"}):
        raise AssertionError(data)
    return data["safety_cfg_shadow"]


def check_findings(reports, expected, *, invalid_read=False):
    compare(*reports)
    for report in reports:
        if not report["fns_solved"] or report["fns_widened"]:
            raise AssertionError(report)
        findings = report["findings"]
        if invalid_read:
            sites = [(f["code"], f["primary"]["col"], f["origin"]["line"]) for f in findings]
            if any(f["primary"]["line"] != 8 or f["invalidation"]["line"] != 7 for f in findings):
                raise AssertionError(findings)
        else:
            sites = [(f["code"], f["primary"]["line"], f["invalidation"]["line"]) for f in findings]
        if sites != expected:
            raise AssertionError((sites, expected))


def invalid_reads():
    # A second report on x can hide the real loan through q on the same line.
    for action, expr, expected in (
        ("consume(x)", "x.n", [("E123", 4, 0)]),
        ("x.close()", "x.n", [("E123", 4, 0)]),
        ("x.close()", "x.n+q.n", [("E123", 4, 0), ("E130", 8, 6)]),
        ("if b: consume(x)", "x.n+q.n", [("E123", 4, 0), ("E130", 8, 6)]),
        ("consume(x)", "x.child.n+q.child.n", [("E123", 4, 0), ("E130", 14, 6)]),
        ("trust { consume(x) }", "q.n+x.n", [("E130", 4, 6), ("E123", 8, 0)]),
    ):
        yield f"""struct Inner: n uint
struct Leaf: n uint, child Inner
Leaf.close(): _=n
consume(v Leaf): _=&v
f(x Leaf,b bool):
 q=&x
 {action}
 _={expr}
""", expected

    for body, expected in (
        ("x.close(); y.close()", [("E123", 2, 0), ("E123", 13, 0)]),
        ("_=x.n+y.n", [("E123", 4, 0), ("E123", 8, 0)]),
        ("_=q.n; x.close()", [("E130", 4, 6), ("E123", 9, 0)]),
        ("x.close(); _=q.n", [("E123", 2, 0), ("E130", 15, 6)]),
    ):
        yield f"""struct Inner: n uint
struct Leaf: n uint, child Inner
Leaf.close(): _=n
consume(v Leaf): _=&v
f(x,y Leaf):
 q=&x
 x.close(); y.close()
 {body}
""", expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, required=True)
    parser.add_argument("--selfhost", type=Path, required=True)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if os.path.samefile(*binaries):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_loans_", dir=ROOT / "target") as directory:
        total, failures = check_prefixes(binaries, directory, prefix_cases())
        single, failed = check_prefixes(binaries[-1:], directory, string_cases())
        for name, stale, source in cases():
            total += 1
            path = Path(directory) / f"{name}.qq"
            path.write_text(source)
            try:
                reports = [shadow(binary, path.relative_to(ROOT), stale) for binary in binaries]
                line = len(source.splitlines())
                check_findings(reports, [("E130", line, line - 1)] if stale else [])
            except AssertionError as error:
                print("FAIL", name, error)
                failures += 1
        path = Path(directory) / "read.qq"
        for source, expected in invalid_reads():
            total += 1
            path.write_text(source)
            try:
                reports = [run(binary, path.relative_to(ROOT), False)[0] for binary in binaries]
                check_findings(reports, expected, invalid_read=True)
            except AssertionError as error:
                print("FAIL", source, error)
                failures += 1
    print(f"Projection loans {total - failures}/{total} paired cases passed")
    print(f"Projection loans {single - failed}/{single} Selfhost-only cases passed")
    return int(failures + failed != 0)


if __name__ == "__main__":
    raise SystemExit(main())
