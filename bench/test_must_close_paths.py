#!/usr/bin/env python3
"""Check definite cleanup across function entry, branches, and exits."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from safety_cfg_cutover import ROOT


OWNER = """mut closes uint=0
struct Owner: n uint
Owner.close() uses state: closes+=n
"""
READY = """ready(stop bool) bool!bad:
 !stop else fail bad
 true
"""
RUNTIME = """main() int uses state:
 a=exercise(true)
 b=exercise(false)
 if a!=2 || b!=7: return 1
 if closes!=2: return 2
 0
"""
PREFIX = """close_and_check(p *Owner) bool uses state:
 p.close()
 true
release(p *Owner,stop bool) uint uses state:
 req close_and_check(p)
 req (if stop {return 2} else: false)
 p.close()
 7
exercise(stop bool) uint uses state:
 x=Owner{1}
 release(&x,stop)
"""
PREFIX_MAIN = """main() int uses state:
 a=exercise(true)
 if closes!=1: return 100
 a as int
"""
DEFERRED_HELPER = """remember(v *Owner) bool uses state:
 v.close()
 true
"""

CONDITIONAL = "helper may leave 'x' only conditionally closed"


TWO_ERRORS = """ready(which uint) bool!one|two:
 which!=1 else fail one
 which!=2 else fail two
 true
"""
RUN_CHECKED = (("interp", 0), ("native", 0, "--release"))


def fixture(name, source, rejects=False, main="", runs=()):
    expected = [("E123", len(source.splitlines()), 2, CONDITIONAL)] if rejects else []
    return name, source + main, expected, runs


def cases():
    for name, req, result, close, rejects in (
        ("return_before_close", "if stop {return 2} else: true", "uint", "p.close()", True),
        ("fail_before_close", "if stop {fail bad} else: true", "uint!bad", "p.close()", True),
        ("propagate_before_close", "ready(stop)?", "uint!bad", "p.close()", True),
        ("return_before_defer", "if stop {return 2} else: true", "uint", "defer p.close()", True),
        ("pure_precondition", "!stop", "uint", "p.close()", False),
        ("close_before_return", "if stop {p.close(); return 2} else: true", "uint", "p.close()", False),
        ("close_before_fail", "if stop {p.close(); fail bad} else: true", "uint!bad", "p.close()", False),
    ):
        helper = READY if name == "propagate_before_close" else ""
        catch = " !bad: 1" if result.endswith("!bad") else ""
        text = OWNER + helper + f"""release(p *Owner,stop bool) {result} uses state req ({req}):
 {close}
 7
forward(p *Owner,stop bool) uint uses state:
 release(p,stop){catch}
exercise(stop bool) uint uses state:
 x=Owner{{1}}
 forward(&x,stop)
"""
        run = (("interp", 0),) if name == "close_before_return" else ()
        yield fixture(name, text, rejects, RUNTIME if run else "", run)
    yield fixture("prior_precondition_closes", OWNER + PREFIX, main=PREFIX_MAIN, runs=(
        ("native", 2, "--release"),
        ("native", 7, "--release", "--unchecked"),
    ))


def precondition_evaluation():
    for name, condition, rejects in (
        ("logical_and_closes_on_left", "(close_and_check(p) && true)", False),
        ("logical_or_closes_on_left", "(close_and_check(p) || false)", False),
        ("logical_or_can_skip_close", "(stop || close_and_check(p))", True),
        ("logical_rhs_return_after_close", "(close_and_check(p) && if stop {return 2} else: true)", False),
        ("bitwise_and_evaluates_rhs", "(1 & close_and_check(p))==1", False),
        ("reborrow_keeps_call_argument", "close_and_check(&*p)", False),
        ("coalesce_closes_on_left", "(close_and_check(p) ?? false)", False),
    ):
        prefix = PREFIX.replace("req close_and_check(p)", f"req {condition}", 1)
        if name == "coalesce_closes_on_left":
            prefix = prefix.replace("Owner) bool", "Owner) ?bool", 1)
        elif name == "bitwise_and_evaluates_rhs":
            prefix = prefix.replace("Owner) bool", "Owner) uint", 1).replace("\n true\n", "\n 1\n", 1)
        runs = () if rejects else (("interp", 2), ("native", 2, "--release"))
        yield fixture(name, OWNER + prefix, rejects, "" if rejects else PREFIX_MAIN, runs)


def tuple_rebinding():
    text = OWNER + """release(p,q *Owner,stop bool) uint uses state req (if stop {
 a=p
 a,_=(q,true)
 a.close()
 return 2
} else: true):
 p.close()
 7
exercise(stop bool) uint uses state:
 x=Owner{1}
 y=Owner{2}
 release(&x,&y,stop)
"""
    yield fixture("tuple_replaces_close_binding", text, True)
    text = OWNER + """release(p,q *Owner) uses state:
 a=p
 a,_=(q,true)
 _=a
 p.close()
exercise() uses state:
 x=Owner{1}
 y=Owner{2}
 release(&x,&y)
"""
    main = """main() int uses state:
 exercise()
 if closes!=3: return 1
 0
"""
    yield fixture("tuple_preserves_independent_close", text, main=main, runs=RUN_CHECKED)


def rebind_cases():
    same = "same(q *Owner) *Owner: q\n"
    for name, prefix, body, rejects in (
        ("rebind_after_close", "p.close(); p=q; return 2", "p.close()", False),
        ("rebind_after_close_before_defer", "p.close(); p=q; return 2", "defer p.close()", False),
        ("rebind_after_close_before_arithmetic", "p.close(); p=q; return 2", "_ = closes+1\n p.close()", False),
        ("rebind_before_close", "p=q; p.close(); return 2", "p.close()", True),
        ("rebind_continues", "p=q; true", "p.close()", True),
        ("rebind_same_origin", "a=p; if take: a=p; a.close(); return 2", "p.close()", False),
        ("rebind_unknown_origin", "a=same(q); if take: a=p; a.close(); return 2", "p.close()", True),
    ):
        helpers = same if name == "rebind_unknown_origin" else ""
        text = OWNER + helpers + f"""release(p,q *Owner,stop,take bool) uint uses state:
 req (if stop {{{prefix}}} else: true)
 {body}
 7
exercise(stop,take bool) uint uses state:
 x=Owner{{1}}; y=Owner{{2}}
 release(&x,&y,stop,take)
"""
        yield fixture(name, text, rejects)


def error_paths():
    for name, original, handled, rejects in (
        ("catch_keeps_error_binding", "p", "q", False),
        ("catch_cannot_use_handled_binding", "q", "p", True),
    ):
        source = OWNER + TWO_ERRORS + f"""release(p,q *Owner,which uint,checked bool) uint uses state req (if checked {{
 a={original}
 result=(ready(which) catch {{one: {{a={handled}; true}}}}) !two: {{a.close(); return 2}}
 result
}} else: true):
 p.close()
 7
exercise(which uint) uint uses state:
 x=Owner{{1}}
 y=Owner{{2}}
 release(&x,&y,which,which!=0)
"""
        main = """main() int uses state:
 a=exercise(0)
 b=exercise(1)
 c=exercise(2)
 if a!=7 || b!=7 || c!=2: return 1
 if closes!=9: return 2
 0
"""
        yield fixture(name, source, rejects, main if not rejects else "", RUN_CHECKED if not rejects else ())

    for name, body, rejects in (
        ("defer_covers_error_and_return", "p.close()", False),
        ("conditional_defer_on_error_and_return", "{if mode==4: p.close()}", True),
    ):
        source = OWNER + TWO_ERRORS + f"""release(p *Owner,mode uint) uint!one|two uses state req (if mode!=0 {{
 defer {body}
 _=ready(mode)?
 return 2
}} else: true):
 p.close()
 7
exercise(mode uint) uint uses state:
 x=Owner{{1}}
 release(&x,mode) !_ {{3}}
"""
        main = """main() int uses state:
 a=exercise(0)
 b=exercise(1)
 c=exercise(3)
 if a!=7 || b!=3 || c!=2: return 1
 if closes!=3: return 2
 0
"""
        yield fixture(name, source, rejects, main if not rejects else "", RUN_CHECKED if not rejects else ())


def deferred_bindings():
    for name, rebind, rejects in (
        ("defer_keeps_binding", "a=p", False),
        ("defer_observes_new_binding", "a=q", True),
        ("later_defer_rebinds", "defer {a=q}", True),
    ):
        source = OWNER + DEFERRED_HELPER + f"""release(p,q *Owner,stop bool) uint uses state req (if stop {{
 a=p
 defer {{_ = remember(a)}}
 {rebind}
 return 2
}} else: true):
 p.close()
 7
exercise(stop bool) uint uses state:
 x=Owner{{1}}
 y=Owner{{2}}
 release(&x,&y,stop)
"""
        yield fixture(name, source, rejects)



def pending_continuations():
    cleanup = " defer {_ = remember(a)}"
    trapped = "  a=q\n  trap()"
    guard_exit = "if stop {a=q; trap(); 2} else {a=q; trap(); 2}"
    for name, body, rejects in (
        ("first_arm_traps_after_rebind", f"{cleanup}\n if stop:\n{trapped}", False),
        ("second_arm_traps_after_rebind", f"{cleanup}\n if !stop: _=stop\n else:\n{trapped}", False),
        ("match_arm_traps_after_rebind", f"{cleanup}\n match stop:\n  true: {{a=q; trap()}}\n  false: _=stop", False),
        ("guard_operand_traps_after_rebind", f"{cleanup}\n !stop else return ({guard_exit})", False),
        ("returning_arm_rebinds", f"{cleanup}\n if stop {{a=q; return 2}}", True),
        ("continuing_arm_rebinds", f"{cleanup}\n if stop: a=q", True),
        ("branch_cleanup_before_continuation",
         " if !stop:\n  defer {_ = remember(a)}\n else: trap()\n if closes!=1: trap()", False),
    ):
        source = OWNER + DEFERRED_HELPER + f"""release(p,q *Owner,stop bool) uint uses state,panic:
 a=p
{body}
 7
exercise(stop bool) uint uses state,panic:
 x=Owner{{1}}
 y=Owner{{2}}
 release(&x,&y,stop)
"""
        main = """main() int uses state,panic:
 if exercise(false)!=7 || closes!=3: return 1
 0
"""
        yield fixture(name, source, rejects, "" if rejects else main, () if rejects else RUN_CHECKED)

    source = OWNER + DEFERRED_HELPER + TWO_ERRORS + """release(p,q *Owner,which uint) uint uses state,panic:
 a=p
 defer {_ = remember(a)}
 ok=(ready(which) catch {one: {a=q; trap(); true}}) !two: {false}
 if ok: return 7
 2
exercise(which uint) uint uses state,panic:
 x=Owner{1}
 y=Owner{2}
 release(&x,&y,which)
main() int uses state,panic:
 a=exercise(0)
 b=exercise(2)
 if a!=7 || b!=2 || closes!=6: return 1
 0
"""
    yield fixture("nested_catch_keeps_pending_cleanup", source, runs=RUN_CHECKED)


def scoped_requirements():
    for name, prefix in (
        ("discarded_binding_address", "_ = &p"),
        ("loop_binding_shadows_parameter", "for p in 0..1: _ = p"),
    ):
        source = OWNER + f"""release(p *Owner) uint uses state req (if true {{
 {prefix}
 true
}} else: true):
 p.close()
 7
exercise() uint uses state:
 x=Owner{{1}}
 release(&x)
"""
        yield fixture(name, source)
    source = OWNER + READY + """release(p *Owner,stop bool,xs []uint) uint!bad uses state req (if stop {
 for v in xs if ready(stop)?: _ = v
 true
} else: true):
 p.close()
 7
exercise(stop bool) uint uses state:
 x=Owner{1}
 xs=[1]
 release(&x,stop,xs[..]) !bad: 1
"""
    yield fixture("iterator_filter_error", source, True)


def assignment_and_dispatch():
    source = OWNER + """release(p *Owner) uses state:
 p.n=2
 p.close()
exercise() uses state:
 x=Owner{1}
 release(&x)
main() int uses state:
 exercise()
 if closes!=2: return 1
 0
"""
    yield fixture("scalar_field_write", source, runs=RUN_CHECKED)

    source = OWNER + """ready(v bool) bool!bad:
 v else fail bad
 true
release(p,q *Owner,stop bool) uint uses state req (if stop {
 ready(if stop {p.close(); return 2; true} else {p.close(); return 2; true}) !bad {p=q; true}
} else: true):
 p.close()
 7
exercise(stop bool) uint uses state:
 x=Owner{1}
 y=Owner{2}
 release(&x,&y,stop)
main() int uses state:
 early=exercise(true)
 normal=exercise(false)
 if early!=2 || normal!=7 || closes!=6: return 1
 0
"""
    yield fixture("return_before_dispatch", source, runs=RUN_CHECKED)


def ordinary_bindings():
    for name, branches in (
        ("close_then_rebind_in_first_arm", " if choose {p.close(); p=&q} else: p.close()"),
        ("close_then_rebind_in_second_arm", " if choose: p.close()\n else {p.close(); p=&q}"),
    ):
        source = OWNER + f"""release(p *Owner,choose bool) uses state:
 q=Owner{{2}}
{branches}
exercise(choose bool) uses state:
 x=Owner{{1}}
 release(&x,choose)
main() int uses state:
 exercise(true)
 exercise(false)
 if closes!=6: return 1
 0
"""
        yield fixture(name, source, runs=RUN_CHECKED)

    source = OWNER + """release(p *Owner) uses state:
 a=p
 a=p
 a.close()
exercise() uses state:
 x=Owner{1}
 release(&x)
"""
    yield fixture("same_owner_rebind_before_close", source)

    source = OWNER + """close_and_check(p *Owner) bool uses state:
 p.close()
 false
release(p *Owner,choose bool) uses state:
 if choose: p.close()
 elif close_and_check(p): _=choose
exercise(choose bool) uses state:
 x=Owner{1}
 release(&x,choose)
main() int uses state:
 exercise(false)
 exercise(true)
 if closes!=2: return 1
 0
"""
    yield fixture("close_in_elif_condition", source, runs=RUN_CHECKED)

    source = OWNER + """release(p *Owner,leave bool) uses state:
 if leave:
  p.close()
  return
 while true:
  _=leave
exercise(leave bool) uses state:
 x=Owner{1}
 release(&x,leave)
"""
    yield fixture("close_on_only_returning_path", source)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    compilers = args.stage0.resolve(), args.selfhost.resolve()
    if compilers[0].samefile(compilers[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    environment = dict(os.environ, QQ_STD=str(ROOT / "std"))
    failures = []
    suite = (*cases(), *rebind_cases(), *error_paths(), *deferred_bindings(),
             *scoped_requirements(), *assignment_and_dispatch(), *precondition_evaluation(), *tuple_rebinding(),
             *ordinary_bindings(), *pending_continuations())
    with tempfile.TemporaryDirectory(prefix="qq_must_close_") as folder:
        source = Path(folder).resolve() / "main.qq"
        for name, text, expected, run in suite:
            source.write_text(text, encoding="utf-8")
            for compiler in compilers:
                check = subprocess.run([compiler, "check", "--no-cache", "--json", source],
                                       env=environment, text=True, capture_output=True, timeout=30)
                if check.returncode != int(bool(expected)):
                    failures.append((compiler, name, check.returncode, expected, check.stdout, check.stderr))
                    continue
                report = json.loads(check.stdout)
                errors = report.get("errors", [])
                actual = [(e["code"], e["line"], e["col"], e["msg"]) for e in errors]
                if (actual != expected or report.get("ok") is not (not expected)
                        or any(Path(e["file"]).resolve() != source for e in errors)):
                    failures.append((compiler, name, actual, expected))
                for target, status, *options in run:
                    result = subprocess.run([compiler, "run", "-t", target, *options, source],
                                            env=environment, text=True, capture_output=True, timeout=30)
                    if result.returncode != status or result.stdout or result.stderr:
                        failures.append((compiler, name, options, result.returncode, status,
                                         result.stdout, result.stderr))
    if failures:
        raise AssertionError(failures)
    print(f"{len(suite)} definite cleanup cases pass in both compilers")


if __name__ == "__main__":
    main()
