# SPDX-License-Identifier: Apache-2.0
"""Check which owners function contracts may read, replace or consume."""
import argparse
from pathlib import Path
import tempfile

from cases import Case
from safety_cfg_cutover import ROOT, invoke, signature
from scfg_cutover_report import GateError, check_fixture_paths, function_coverage
from scfg_test_args import matching_results, parse_compilers


HEADER = """struct Owner: n uint
Owner.close(): n=0
struct Pair: left,right Owner
struct Box: ptr *Owner, own Owner
struct Shelf: items Owner[2]
take(o Owner) bool: o.n==1
finish(o *Owner) bool:
 o.close()
 true
"""
PARAM = "a contract cannot move or close an owning parameter"
LOCAL = "a postcondition cannot move or close an owning local"
MOVED = "use of moved owning value"
CLOSED = "use of closed/freed value"

REPLACE = "cannot drop the old value automatically (mutate in place or assign directly to the owner)"
FIELD = "field(c *Box) *Owner: "


def predicate(*lines, condition="true"):
    return "if " + condition + " {\n " + "\n ".join(lines) + "\n} else { true }"


def cases():
    for clause in ("req", "ens"):
        for name, param, test, error in (
            ("move", "p Owner", "take(p)", PARAM),
            ("read", "p Owner", "p.n==1", None),
            ("alias", "p Owner", predicate("v=&p", "finish(v)"), PARAM),
            ("shadow", "p Owner", predicate("p Owner=Owner{2}", "take(p)"), None),
            ("pointer", "p Box", "finish(p.ptr)", None),
            ("unreachable", "p Owner", predicate("take(p)", condition="false"), None),
        ):
            yield f"{clause}_{name}", f"run({param}) uint {clause} {test}: 1", error

        # Only a requirement can replace a parameter before the body takes ownership.
        for name, param, test, owned in (
            ("field", "p Box", predicate("v=&p.own", "*v=Owner{2}", "true"), True),
            ("temporary", "p Owner", predicate("x=Owner{4}", "v=&x", "*v=Owner{2}", "true"), False),
            ("branch", "p Owner,k bool", predicate("v=&p", "*v=Owner{2}", "true", condition="k"), True),
            ("element", "p Shelf", predicate("p.items[0]=Owner{2}", "true"), True),
            ("array", "p Shelf,i uint", predicate("v=&p", "v.items[i]=Owner{2}", "true"), True),
            ("array_ref", "p Shelf", predicate("v=&p.items", "(*v)[0]=Owner{2}", "true"), True),
            ("element_ref", "p Shelf", predicate("v=&p.items[0]", "*v=Owner{2}", "true"), True),
            ("fresh", "p Shelf",
             predicate("x=Shelf{[Owner{3},Owner{4}]}", "v=&x", "v.items[0]=Owner{2}", "true"), False),
        ):
            error = PARAM if clause == "ens" and owned else None
            yield f"{clause}_replace_{name}", f"run({param}) uint {clause} {test}: 1", error

    # An early return still runs cleanup registered inside the requirement.
    for target, error in (("p", PARAM), ("v", None)):
        test = predicate("v=Owner{1}", f"defer {target}.close()", "return 1", condition="ok")
        yield f"early_cleanup_{target}", f"run(p Owner,ok bool) uint req {test} ens true: 1", error
    for name, source, error in (("early_field", "p.own", PARAM), ("early_fresh", "Owner{1}", None)):
        test = predicate("return " + source, condition="ok")
        yield name, f"run(p Box,ok bool) Owner req {test}: p.own", error

    for name, test, error in (
        ("move", "take(x)", LOCAL),
        ("read", "v.n==1", None),
        ("close", "finish(v)", LOCAL),
        ("replace", predicate("*v=Owner{2}", "true"), LOCAL),
        ("shadow", predicate("x Owner=Owner{2}", "take(x)"), None),
    ):
        yield f"local_{name}", f"run() uint ens {test}:\n x=Owner{{1}}\n v=&x\n 1", error

    replace = predicate("v=&x", "v.items[0]=Owner{2}", "true")
    result = predicate("v=&ret", "v.items[0]=Owner{2}", "true")
    yield "local_array", f"run() uint ens {replace}:\n x=Shelf{{[Owner{{3}},Owner{{4}}]}}\n 1", LOCAL
    yield "result_array", f"run() Shelf ens {result}: Shelf{{[Owner{{3}},Owner{{4}}]}}", None
    yield "two_exits", """run(k bool) uint ens take(x):
 x=Owner{1}
 if k: return 1
 return 0""", LOCAL
    # The clause sees the outer binding, which may point into the returning block.
    for name, bind, test, error in (
        ("rebind", "v=&x", "finish(v)", LOCAL),
        ("shadow", "v *Owner=&x", "finish(v)", None),
        ("read", "v=&x", "v.n==1", None),
    ):
        yield f"nested_{name}", f"""run(p *Owner,k bool) uint!bad ens {test}:
 v=p
 if k:
  x=Owner{{1}}
  {bind}
  return 1
 fail bad""", error
    # The implicit tail can be dead while a return or optional propagation still succeeds.
    yield "explicit_success", """run(p Owner,k bool) uint!bad ens take(p):
 if k: return 1
 else: fail bad""", PARAM
    yield "optional_success", """run(p Owner,k ?uint) ?uint!bad ens take(p):
 v=k?
 fail bad""", PARAM
    yield "all_fail", """run(p Owner,k bool) !bad ens take(p):
 if k: fail bad
 else: fail bad""", None
    # A numeric cast can produce an unnamed value that reaches the implicit success.
    for name, ty in (("value", "Choice"), ("pointer", "*Choice")):
        body = f"""enum Choice: Yes, No
run(p Owner,k {ty}) !bad ens take(p):
 match k:
  .Yes: fail bad
  .No: fail bad"""
        yield f"enum_{name}_named", body, PARAM
        yield f"enum_{name}_wild", body + "\n  _: fail bad", None
    yield "branch_move", """run(k bool) Owner ens x.n==1:
 x=Owner{1}
 if k: x
 else: Owner{2}""", MOVED + " 'x'"
    yield "branch_shadow", """run(x Owner,k bool) uint ens x.n==1:
 if k:
  x Owner=Owner{2}
  x.close()
  return 1
 0""", None
    for name, action, error in (
        ("before_cleanup", "defer p.close()", None),
        ("after_close", "p.close()", "use of closed/freed variable 'p'"),
    ):
        yield name, f"run(p Owner) uint ens p.n==1:\n {action}\n return 1", error
    yield "failure", "run(p Owner) uint!bad ens take(p): fail bad", None

    # Each successful predicate must leave the result available to its caller.
    yield "result_move", "run() Owner ens take(ret): Owner{1}", MOVED
    field_move = ("cannot move owning field out of struct. Borrow with '&' for access "
                  "or use 'mem.replace' on a live mutable field")
    yield "result_field_move", "run() Pair ens take(ret.left): Pair{Owner{1},Owner{2}}", field_move
    yield "result_read", "run() Owner ens ret.n==1 ens ret.n<7: Owner{1}", None
    yield "result_close", "run() Owner ens finish(&ret): Owner{1}", CLOSED
    for name, test, error in (
        ("field_read", "ret.left.n==1", None),
        ("field_close", "finish(&ret.left)", CLOSED),
        ("restored", predicate("ret.left.close()", "ret.left=Owner{3}", "true"), None),
        ("late_restore", predicate("ret.left.close()", "true") + " ens " +
         predicate("ret.left=Owner{3}", "true"), CLOSED),
    ):
        yield f"result_{name}", f"run() Pair ens {test}: Pair{{Owner{{1}},Owner{{2}}}}", error

    # A replacement can require explicit cleanup even when the destination belongs to the caller.
    grid = "struct Grid: cells Box[2]\n"
    view = "struct Cell: borrowed []Owner, own Owner[2]\n"
    refs = "struct Ref: ptrs [2]*Owner, item Owner\n"
    for clause in ("req", "ens"):
        owned = PARAM if clause == "ens" else None
        returned = (PARAM, REPLACE) if owned else REPLACE
        for name, decl, param, alias, target, error in (
            ("indexed_slot", grid, "p Grid", "&p.cells[0].own", "*v", owned),
            ("indexed_pointer", grid, "p Grid", "p.cells[0].ptr", "*v", REPLACE),
            ("indexed_direct", grid, "p Grid", None, "p.cells[0].own", owned),
            ("indexed_indirect", grid, "p Grid", None, "*p.cells[0].ptr", REPLACE),
            ("returned_slot", FIELD + "&c.own\n", "p Box", "field(&p)", "*v", returned),
            ("returned_pointer", FIELD + "c.ptr\n", "p Box", "field(&p)", "*v", REPLACE),
            ("inline_element", view, "p Cell", "&p.own[0]", "*v", owned),
            ("borrowed_element", view, "p Cell", "&p.borrowed[0]", "*v", REPLACE),
            ("pointer_array", refs, "p Ref", "p.ptrs[1]", "*v", REPLACE),
            ("pointer_slot", refs, "p Ref", "&p.ptrs[1]", "**v", REPLACE),
            ("plain_external", "", "p *Shelf", "&p.items[0]", "*v", REPLACE),
        ):
            bind = [f"v={alias}"] if alias else []
            test = predicate(*bind, f"{target}=Owner{{3}}", "true")
            yield f"{clause}_replace_{name}", f"{decl}run({param}) uint {clause} {test}: 1", error


def check(binary, case, path, error):
    rows, marker, status = invoke(binary, case, path, path.parent, ROOT, ("--no-cache",), 60,
                                  require_solver_work=True)
    count = 5 if FIELD in case.code else 4
    if not marker["frontend_ok"] or function_coverage(marker, path, path.parent)[path] != (count, 0, count):
        raise GateError(f"expected all {count} functions to reach the solver, got {marker}")
    check_fixture_paths(rows, path, path.parent)
    messages = error if isinstance(error, tuple) else (error,)
    expected = [("E123", message) for message in messages] if error else []
    actual = [(row["code"], row["msg"]) for row in rows]
    if status != int(bool(error)) or actual != expected:
        raise GateError(f"expected {expected}, got exit {status} and {rows}")
    if case.name == "result_move":
        # The predicate reads the pending result after the argument moves it.
        line = HEADER.count("\n") + 1
        text = case.code.splitlines()[line - 1]
        row, = rows
        move = row.get("mutation", {})
        if (row["line"], row["col"], move.get("line"), move.get("col")) != (
            line, text.index("take(") + 1, line, text.index("ret") + 1
        ):
            raise GateError(f"wrong result read or move site {row}")
    return signature(rows, path.parent)


def main():
    binaries, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    total = passed = 0
    with tempfile.TemporaryDirectory(prefix="scfg_contract_owners_") as folder:
        for name, body, error in cases():
            total += 1
            case = Case(name, "temporal", "check", "err:E123" if error else "pass", HEADER + body + "\n")
            path = Path(folder).resolve() / case.src_rel
            path.write_text(case.code, encoding="utf-8")
            results = []
            for binary in binaries:
                try:
                    results.append(check(binary, case, path, error))
                except GateError as exc:
                    print(f"FAIL {name} {binary} {exc}")
            if len(results) == len(binaries):
                if matching_results(results):
                    passed += 1
                else:
                    print(f"FAIL {name} compiler diagnostics differ {results}")
    print(f"Contract ownership passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
