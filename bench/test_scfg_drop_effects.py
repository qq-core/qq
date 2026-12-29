#!/usr/bin/env python3
"""Compare implicit cleanup diagnostics and origins before and after SCFG cutover."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .cases import Case, build_cases
    from .safety_cfg_cutover import ROOT, check_expectation, invoke, signature
else:
    from cases import Case, build_cases
    from safety_cfg_cutover import ROOT, check_expectation, invoke, signature


def cleanup_loans(shared):
    for name in ("discard_global_drop", "temporary_global_drop", "replacement_global_drop",
                 "field_global_drop", "unpack_global_drop", "scalar_projection",
                 "pending_global_drop", "index_exit_drop", "parameter_drop",
                 "borrowed_receiver_cleanup", "borrowed_index_cleanup"):
        yield shared["owned_fn_" + name]
    yield shared["m3b_projection_global_trust"]
    yield shared["m3b_projection_global_addr"]
    yield shared["m3b_projection_global_addr_close"]

    # Each match arm cleans a temporary before the arm body reads the loan.
    prefix = """mut g=0
enum Mark: hot cold
Mark.close() uses state: g+=1
make() Mark: Mark.hot
run() uses state:
"""
    for name, setup, value, expected in (
        ("temporary", "", "make()", "err:E130"),
        ("named", " use m=make()\n", "m", "pass"),
    ):
        body = setup + f" p=&g\n match {value} {{ hot: _=0, cold: _=1 }}\n _=*p\n"
        yield Case("match_cleanup_" + name, "temporal", "check", expected, prefix + body)

    prefix = """mut g=0
struct Owner: n uint
Owner.close() uses state: g+=1
enum Pair: Two(Owner,Owner), Empty
make() Pair: Pair.Two(Owner{1},Owner{2})
run() uses state:
 p=&g
 match make():
"""
    # An ignored payload is cleaned before the read. A bound payload survives until arm exit.
    for name, bind, read, expected in (
        ("ignored", "_", "", "err:E130"),
        ("bound", "other", "   _=other.n\n", "pass"),
    ):
        body = f"  Two({bind},kept):\n   _=*p\n" + read + "   _=kept.n\n  Empty: _=0\n"
        yield Case("match_cleanup_" + name, "temporal", "check", expected, prefix + body)

    prefix = """mut g=0
mut h=0
struct M: x uint
M.close() uses state: g+=1
call(f Fn() uses state) uses state: f()
forward(f Fn() uses state) uses state: call(f)
change() uses state: _=M{1}.x
"""
    for name, before, action, expected in (
        ("empty_slot", "m M", "m=M{2}", "pass"),
        ("live_slot", "m=M{1}", "m=M{2}", "err:E130"),
        ("self_move", "m=M{1}", "m=m", "pass"),
        ("closed_slot", "m=M{1}; m.close()", "m=M{2}", "pass"),
        ("moved_slot", "m=M{1}; x=m", "m=M{2}", "pass"),
        ("maybe_closed", "m=M{1}; if b: m.close()", "m=M{2}", "err:E130"),
        ("maybe_moved", "m=M{1}; if b: x=m", "m=M{2}", "err:E130"),
        ("callee_temp", "", "change()", "err:E130"),
        ("renewed", "", "change(); p=&g", "pass"),
        ("other_global", "", "forward(|| { h+=1 })", "pass"),
        ("same_global", "", "forward(|| { g+=1 })", "err:E130"),
        ("reader", "", "forward(|| { _=g })", "pass"),
    ):
        body = "".join(" " + line + "\n" for line in (before, "p=&g", action, "_=*p") if line)
        yield Case("cleanup_" + name, "temporal", "check", expected, prefix + "run(b bool) uses state:\n" + body)

    base = shared["owned_fn_borrowed_receiver_cleanup"].code
    yield Case("cleanup_read", "temporal", "check", "pass", base.replace("p.close()", "_=p.n"))
    inline = base.replace("p *Owner", "p *Owner, other Owner").replace("p=&o", "p=&o, other=Owner{2}")
    yield Case("cleanup_inline", "temporal", "check", "pass", inline.replace("p.close()", "other.close()"))


def catch_payload_cases():
    prefix = """mut closed=0
struct Item: n uint
Item.close() uses state: closed+=n
load(n uint) uint!bad(Item): fail bad(Item{n})
take(item Item) uint uses state: item.n
"""
    for name, body, expected in (
        ("catch_payload_drop", "run() uint: load(1) catch bad(item): item.n", "err:E105"),
        ("catch_payload_propagate", """again() uint!late: fail late
run() uint!late:
 load(1) catch bad(item): {
  defer assert(item.n==1)
  again()?
 }""", "err:E105"),
        ("catch_payload_loop", """run() uses state:
 for i in 1..4:
  _=load(i) catch bad(item): take(item)""", "pass"),
        ("catch_payload_return", """load_item(n uint) Item!bad(Item)|stop:
 if n==1: return Item{n}
 if n==2: fail stop
 fail bad(Item{n})
run(n uint) Item!stop: load_item(n) !bad(item): item""", "pass"),
        ("catch_payload_shadow", """run() uses state:
 item=Item{99}
 _=load(1) catch bad(item): take(item)
 assert(item.n==99)""", "pass"),
    ):
        yield Case(name, "cap", "check", expected, prefix + body + "\n")


def fixtures():
    yield from catch_payload_cases()
    shared = {c.name: c for c in build_cases()}
    yield from cleanup_loans(shared)
    for name in ("closure_helper_effects", "closure_cleanup_effects", "owned_fn_invoke_inferred_cleanup",
                 "fn_to_closure_drop_eff_e105", "compose_late_global", "m3b_no_effect",
                 "m3b_missing_effect", "m3b_missing_param_effect", "transfer_optional_read",
                 "transfer_optional_field_read", "transfer_catch_partial_effect", "m3b_field_missing_effect",
                 "m3b_replace_projection_effect", "receiver_cleanup_effect", "m3b_pending_effect",
                 "m3b_pending_field_effect", "m3b_discard_effect", "m3b_discard_defer_effect",
                 "m3b_projection_effect", "m3b_pending_no_exit", "m3b_field_only_effect",
                 "result_partial_empty_ok", "transfer_try", "transfer_ignored"):
        yield shared[name]
    yield from (c for name, c in shared.items() if name.startswith(("closure_alias_", "closure_generic_")))

    temp = """struct Job: n uint
Job.close() uses io: print_u(n)
quiet_make() Job: Job{1}
make() Job uses io:
 print_u(1)
 Job{1}
write() uses io: print_u(2)
"""
    yield Case("temporary_call_origins", "cap", "check", "err:E105", temp + """same_expression():
 _ = make()
later_expression():
 _ = quiet_make()
 write()
cleanup_only():
 _ = quiet_make()
move_result() Job:
 make()
""", min_count=4, must_contain=(
        ":9:6: note: calling 'make' requires io",
        ":12:2: note: calling 'write' requires io",
        ":14:6: note: implicit cleanup calling 'Job.close' requires io",
        ":16:2: note: calling 'make' requires io",
    ))
    yield Case("temporary_global_origins", "cap", "check", "err:E105", temp + """mut projected = quiet_make().n
mut invoked = make().n
""", min_count=2, must_contain=(
        ":8:17: note: implicit cleanup calling 'Job.close' requires io",
        ":9:15: note: calling 'make' requires io",
    ))

    prefix = """struct Owner: n uint
Owner.close() uses io: print_u(n)
"""
    for name, code, expected in (
        ("early", "run(b bool) Owner { q=Owner{1}; if b { return q }; q }", "pass"),
        ("early_exit", "run(b bool) Owner { q=Owner{1}; if b { return q }; Owner{2} }", "err:E105"),
        ("branch_move", "run(q Owner,b bool) Owner: if b: q else: q", "pass"),
        ("branch_drop", "run(q Owner,b bool) Owner: if b: q else: Owner{1}", "err:E105"),
        ("match_move", "run(q Owner,b bool) Owner: match b { true: q; _: q }", "pass"),
        ("match_value", "run(q Owner,b bool) Owner { r=match b { true: q; false: q }; r }", "pass"),
        ("match_exit", "run(q Owner,b bool) Owner { match b { true: return q }; Owner{1} }", "err:E105"),
        ("loop_move", "run() Owner { for i..3 { q=Owner{i}; return q }; Owner{4} }", "pass"),
        ("loop_drop", "run(): for i..3 { q=Owner{i} }", "err:E105"),
        ("replace", "run() Owner { q=Owner{1}; q=Owner{2}; q }", "err:E105"),
        ("catch_all", """read()!empty: fail empty
run() Owner { q=Owner{1}; (read() catch {empty: {}})?; q }""", "pass"),
        ("wide", "run():\n" + "".join(f" v{i}={i}\n" for i in range(64)) + " q=Owner{v63}", "err:E105"),
    ):
        yield Case(name, "cap", "check", expected, prefix + code + "\n")

    prefix += "get(b bool) ?Owner: if b: Owner{1} else: none\n"
    for name, body, expected in (
        ("optional_return", "if x=get(b): return x", "pass"),
        ("optional_else", "if b: return none; elif x=get(c): return x", "pass"),
        ("optional_live", "if x=get(b) { if c: return x }", "err:E105"),
        ("optional_loop", "while get(b) as x: return x", "pass"),
        ("optional_replace", "if x=get(b) { x=Owner{2}; return x }", "err:E105"),
    ):
        code = f"run(b,c bool) ?Owner {{ {body}; none }}\n"
        yield Case(name, "cap", "check", expected, prefix + code)

    prefix = """struct Leaf: n uint
Leaf.close() uses io: print_u(n)
struct Pair: x Leaf, n uint
gate(ok bool) uint!bad { ok else bad; 4 }
relay(x Leaf,n uint) Leaf: x
mk() Leaf: Leaf{1}
try_make(ok bool) Leaf!bad: Leaf{gate(ok)?}
"""
    for name, body, expected in (
        ("pending_name", "run(b bool) Leaf!bad { v=mk(); relay(v,gate(b)?) }", "err:E105"),
        ("pending_field_name", "run(b bool) Pair!bad { v=mk(); Pair{v,gate(b)?} }", "err:E105"),
        ("pending_call_first", "run(b bool) Leaf!bad: relay(n=gate(b)?,x=mk())", "pass"),
        ("pending_field_first", "run(b bool) Pair!bad: Pair{n=gate(b)? x=mk()}", "pass"),
        ("pending_array", "run(b bool) Leaf[2]!bad: [mk(),Leaf{gate(b)?}]", "err:E105"),
        ("pending_try", "run(b bool) Leaf!bad: relay(try_make(b)?,gate(b)?)", "err:E105"),
        ("pending_handled", "run(b bool) Leaf: relay(mk(),(gate(b) catch {_: 7})?)", "pass"),
        ("discard_branch", "run(b bool): _=if b: mk() else: mk()", "err:E105"),
        ("discard_named", "run() { v=mk(); _=v }", "err:E105"),
        ("discard_try", "run(b bool)!bad: _=try_make(b)?", "err:E105"),
    ):
        yield Case(name, "cap", "check", expected, prefix + body + "\n")

    # Propagation drops the owner on the failure edge. Only success produces a view.
    yield Case("fallible_scanner", "temporal", "check", "pass", """struct Owner: data uint[2]
Owner.close(): data=[0,0]
struct Scanner: src const []uint, pos uint
struct Token: text const []uint
scanner(src const []uint) Scanner: Scanner{=src}
Scanner.next() Token!done:
 if pos>=src.len: fail done
 pos++
 Token{src[pos..]}
check() uint!done:
 use b=Owner{[1,2]}
 sc=scanner(b.data[:])
 t=sc.next()?
 t.text.len
""")

    prefix = """struct Raw: n uint
Raw.close() uses mem: n+=1
struct Box: x Raw
make() Raw: Raw{1}
"""
    for name, body in (
        ("trusted_producer", "run() uint: trust { make().n }"),
        ("reinit_field", "run(b Box) Box { trust { b.x.close() }; b.x=Raw{3}; b }"),
        ("reinit_address", "run(b Box) Box { trust { drop_val(&b.x) }; b.x=Raw{3}; b }"),
    ):
        yield Case(name, "cap", "check", "pass", prefix + body + "\n")

    prefix = """struct Owner: p *uint
Owner.close() uses mem: *p=0
release(p *Owner) uses mem: p.close()
finish(done bool,p *Owner) uses mem { _=p.p; p.close() }
run(p *uint,b bool):
 q=Owner{p}
"""
    for name, code, expected in (
        ("alias_close", "a=&q; trust { a.close() }", "pass"),
        ("helper_close", "trust { release(&q) }", "pass"),
        ("forward_alias", "a=&q; c=a; trust { release(c) }", "pass"),
        ("rebind_alias", "r=Owner{p}; a=&q; trust { a.close(); a=&r; a.close() }", "pass"),
        ("multi_arg", "trust { finish(true,&q) }", "pass"),
        ("match_close", "trust { match b { true: q.close(); _: q.close() } }", "pass"),
        ("both_close", "if b: trust { q.close() } else: trust { q.close() }", "pass"),
        ("one_close", "if b: trust { q.close() }", "err:E105"),
        ("outer_scope", "trust { return }", "err:E105"),
    ):
        yield Case(name, "cap", "check", expected, prefix + " " + code + "\n")


def compare(binary, case, source):
    result = subprocess.run([binary, "check", "--json", *case.check_flags, source],
                            cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
                            text=True, capture_output=True, timeout=30)
    data = json.loads(result.stdout)
    ordinary = [dict(row, level=level) for group, level in (("errors", "error"), ("warnings", "warning"))
                for row in data.get(group, [])]
    check_expectation(case, ordinary, result.returncode)
    rows, marker, status = invoke(binary, case, source, ROOT, ROOT, case.check_flags, 30, True)
    check_expectation(case, rows, status)
    binding_line = {
        "owned_fn_borrowed_receiver_cleanup": 6,
        "owned_fn_borrowed_index_cleanup": 7,
    }.get(case.name)
    sites = ()
    if binding_line is not None:
        sites = (("owner_created", binding_line, 2), ("conflict_op", binding_line + 1, 4))
    elif case.name in ("owned_fn_pending_global_drop", "owned_fn_index_exit_drop"):
        # Both failure edges run this defer. Cutover can identify its scheduling site.
        sites = (("borrow_origin", 9, 2), ("borrow_end", 11, 4), ("conflict_op", 10, 12), ("deferred_cleanup", 10, 2))
    if sites:
        row, = ordinary
        timeline = [dict(kind=kind, file=row["file"], line=line, col=col) for kind, line, col in sites]
        allowed = (timeline,) if binding_line is not None else (timeline, timeline[:-1])
        if row.get("timeline") not in allowed:
            raise AssertionError((case.name, binary, row.get("timeline")))
        ordinary = [dict(row, timeline=timeline)]
    expected, actual = signature(ordinary, source.parent), signature(rows, source.parent)
    # Ownership errors are emitted by the solver after a successful frontend.
    frontend_ok = data["ok"] or case.expected in ("err:E123", "err:E130")
    if marker["frontend_ok"] != frontend_ok or actual != expected:
        raise AssertionError((case.name, binary, expected - actual, actual - expected))
    # Stage 0 emits a source edit and Selfhost a symbolic fix. Each must match its ordinary report.
    for row in rows:
        row.pop("fix", None)
    return signature(rows, source.parent)


def check_catch_escape(binaries, directory):
    code = """import std/str
load() str!message(str.Buf) uses alloc: fail message(str.buf_from("note"))
main() uses alloc:
 text=load() catch message(b): b.as_str()
 assert(text=="note")
"""
    case = Case("catch_payload_escape", "temporal", "check", "err:E130", code)
    source = directory / "catch_payload_escape.qq"
    source.write_text(code)
    for binary in binaries:
        rows, marker, status = invoke(binary, case, source, ROOT, ROOT, (), 30, True)
        check_expectation(case, rows, status)
        if not marker["frontend_ok"] or marker["legacy_safety_runs"] != 0:
            raise AssertionError((binary, marker))


def check_loop_exit(binaries, directory):
    # Pin the cleanup to the producer. Ordinary Selfhost points at the loop keyword.
    code = """struct Owner: n uint
Owner.close() uses io: print_u(n)
get(b bool) ?Owner: if b: Owner{1} else: none
run(b bool):
 while get(b) as x: break
"""
    case = Case("optional_break", "cap", "check", "err:E105", code)
    source = directory / "optional_break.qq"
    source.write_text(code)
    for binary in binaries:
        rows, marker, status = invoke(binary, case, source, ROOT, ROOT, (), 30, True)
        check_expectation(case, rows, status)
        row, = rows
        origin = row["origin"]
        if marker["frontend_ok"] or (row["line"], row["col"]) != (4, 1):
            raise AssertionError((binary, marker, row))
        if (origin["line"], origin["col"]) != (5, 8) or "Owner.close" not in origin["reason"]:
            raise AssertionError((binary, row))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if os.path.samefile(*binaries):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    cases = list(fixtures())
    with tempfile.TemporaryDirectory(dir=ROOT / "target") as folder:
        check_loop_exit(binaries, Path(folder))
        check_catch_escape(binaries, Path(folder))
        for case in cases:
            source = Path(folder) / (case.name + ".qq")
            source.write_text(case.code, encoding="utf-8")
            first, second = (compare(binary, case, source) for binary in binaries)
            if first != second:
                raise AssertionError((case.name, first - second, second - first))
    print(f"SCFG cleanup effects passed for {len(cases) + 2} paired fixtures")


if __name__ == "__main__":
    main()
