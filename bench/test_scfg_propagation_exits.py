#!/usr/bin/env python3
"""Check that a summary counts closes before each typed expression exit."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from scfg_cutover_report import check_report
from scfg_test_args import parse_compilers


ROOT = Path(__file__).resolve().parents[1]
DEFS = """struct Owner: n uint
Owner.close(): n=0
Owner.reject(unused uint) uint!bad: fail bad
finish(p *Owner) uint:
 p.close()
 1
req_may_leave(p *Owner,ok bool) uint req (if ok { return 7 } else: true):
 p.close()
 1
req_closes(p *Owner,ok bool) uint req (if ok { return finish(p) } else: true):
 p.close()
 1
relay_requirement(p *Owner,ok bool) uint: req_may_leave(p,ok)
consume(p *Owner,a,b uint) uint:
 p.close()
 a+b
maybe(ok bool) uint!bad:
 ok else fail bad
 0
close_and_maybe(p *Owner,ok bool) uint!bad:
 p.close()
 maybe(ok)?
optional(ok bool) ?uint:
 if ok: return 1
 none
optional_then_fail(ok bool) ?uint!bad:
 _=optional(ok)?
 fail bad
plain() uint: 2
mix(mode uint) uint!bad|other:
 if mode==0: fail bad
 if mode==1: fail other
 1
never_ok(mode uint) uint!bad|other:
 if mode==0: fail bad
 fail other
struct Sink: n uint
Sink.accept(v uint) uint: v+n
sink(ok bool) Sink!bad:
 ok else fail bad
 Sink{1}
values(p *Owner) uint[2]:
 p.close()
 [4,5]
"""
CALLER = """exercise(ok bool,mode uint):
 a=Owner{1}
 b=Owner{2}
 _=verify(&a,&b,ok,mode) !bad: 0
"""
OPTIONAL_CALLER = """exercise(ok bool,mode uint):
 a=Owner{1}
 b=Owner{2}
 _=verify(&a,&b,ok,mode) ?? 0
"""


def budget_body(xors):
    value = "^".join(["mode"] * (xors + 1))
    return f"_=p.reject({value}) !bad: finish(p)"


CASES = (
    ("exit_then_close", "_=maybe(ok)?\n p.close()", ("a",)),
    ("close_then_exit", "p.close()\n _=maybe(ok)?", ()),
    ("close_in_fallible_operand", "_=consume(p,1,maybe(ok)?)", ("a",)),
    ("completed_prior_operand", "_=consume(p,finish(q),maybe(ok)?)", ("a",)),
    ("enclosing_try", "_=close_and_maybe(p,ok)?", ()),
    ("fallible_receiver", "_=(sink(ok)?).accept(finish(p))", ("a",)),
    ("index_base_first", "_=values(p)[maybe(ok)?]", ()),
    ("slice_base_first", "_=values(p)[maybe(ok)?:]", ()),
    ("infallible_try", "_=plain()?\n p.close()", ()),
    ("caught_error", "_=maybe(ok) !bad: 0\n p.close()", ()),
    ("catch_can_succeed", "_=maybe(ok) !bad: finish(p)", ("a",)),
    ("catch_optional_none", "_=optional_then_fail(ok) !bad: finish(p)", ("a",)),
    ("requirement_exit_before_close", "_=req_may_leave(p,ok)", ("a",)),
    ("requirement_exit_after_close", "_=req_closes(p,ok)", ()),
    ("catch_transitive_requirement", "_=never_ok(mode) catch { bad: relay_requirement(p,ok); other: finish(p) }", ("a",)),
    ("catch_always_fails", "_=never_ok(mode) catch { bad: finish(p); other: finish(p) }", ()),
    ("catch_one_arm_closes", "_=never_ok(mode) catch { bad: finish(p); other: 0 }", ("a",)),
    ("catch_residual_failure", "_=never_ok(mode) catch { bad: finish(p) }?", ("a",)),
    ("catch_proof_limit", budget_body(61), ()),
    ("catch_proof_limit_exhausted", budget_body(62), ("a",)),
    ("unmatched_error", "_=mix(mode) catch { other: 0 }?\n p.close()", ("a",)),
    ("handled_all_errors", "_=mix(mode) catch { bad: 0; other: 0 }?\n p.close()", ()),
    ("coalesce_rhs", "_=optional(ok) ?? finish(p)", ("a",)),
    ("logic_rhs", "_=ok && (finish(p)==0)", ("a",)),
    ("optional_try", "_=optional(ok)?\n p.close()", ("a",)),
)


def source(name, body):
    caller, result = CALLER, "uint!bad"
    if name == "optional_try":
        caller, result = OPTIONAL_CALLER, "?uint"
    if name == "catch_residual_failure":
        caller, result = CALLER.replace("!bad:", "!other:"), "uint!other"
    signature = f"verify(p,q *Owner,ok bool,mode uint) {result}:\n"
    return DEFS + signature + " " + body + "\n 1\n" + caller


def invoke(binary, path):
    run = subprocess.run([str(binary), "check", "--json", "--no-cache",
                          "--safety-cfg-cutover", str(path)],
                         cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
                         capture_output=True, text=True, timeout=40)
    data = json.loads(run.stdout)
    rows = check_report(data, run.returncode, require_solver_work=True)
    report = data["safety_cfg_cutover"]
    if not report["frontend_ok"] or not report["fns_checked"]:
        raise AssertionError((binary, path, data))
    errors = [row for row in rows if row["level"] == "error"]
    if any((ROOT / row["file"]).resolve() != path for row in errors):
        raise AssertionError((binary, path, errors))
    return run.returncode, [(row["code"], row["line"], row["msg"]) for row in errors]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    binaries, mode = parse_compilers(parser)
    with tempfile.TemporaryDirectory(prefix="scfg_propagation_") as directory:
        for name, body, conditional in CASES:
            path = Path(directory).resolve() / f"{name}.qq"
            program = source(name, body)
            path.write_text(program, encoding="utf-8")
            expected = [("E123", len(program.splitlines()), f"helper may leave '{owner}' only conditionally closed")
                        for owner in conditional]
            for binary in binaries:
                status, errors = invoke(binary, path)
                if status != int(bool(expected)) or sorted(errors) != sorted(expected):
                    raise AssertionError((binary, name, errors, expected))
    print(f"PASS {len(CASES)} {mode} propagation exit cases")


if __name__ == "__main__":
    main()
