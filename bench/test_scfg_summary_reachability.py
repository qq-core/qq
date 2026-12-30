#!/usr/bin/env python3
"""Check reachable caller effects across early exits and fixed array iteration."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .scfg_test_args import matching_results, parse_compilers
    from .test_scfg_cutover_gate import check
else:
    from scfg_test_args import matching_results, parse_compilers
    from test_scfg_cutover_gate import check


def exit_cases(deferred):
    header = """import std/vec
struct State: items Vec<uint>
update(x,y *State,flag bool) uint uses alloc:
 p=x
"""
    write = "defer p.items.push(1)" if deferred else "p.items.push(1)"
    callers = """see(a *uint,n uint): *a+=n
first(x,y *State,flag bool) uses alloc:
 see(&x.items[0],update(x,y,flag))
second(x,y *State,flag bool) uses alloc:
 see(&y.items[0],update(x,y,flag))
"""
    for name, body, first, second in (
        ("return_before", f"return 0\n {write}", False, False),
        ("return_after", f"{write}\n return 0\n p=y", True, False),
        ("both_if_arms", f"if flag: return 0\n else: return 0\n {write}", False, False),
        ("one_if_arm", f"if flag: return 0\n {write}", True, False),
        ("both_match_arms", f"match flag:\n  true: return 0\n  false: return 0\n {write}", False, False),
        ("one_match_arm", f"match flag:\n  true: return 0\n {write}", True, False),
        ("break_before", f"while flag:\n  break\n  {write}", False, False),
        ("break_after", f"while flag:\n  {write}\n  break\n  p=y", True, False),
        ("continue_before", f"for _..2:\n  continue\n  {write}", False, False),
        ("endless_loop", f"while true: continue\n {write}", False, False),
        ("loop_break", f"while true: break\n {write}", True, False),
        ("new_owner", f"p=y\n {write}", False, True),
    ):
        helper = header + f" {body}\n 1\n"
        line = helper.count("\n")
        expected = [("E132", line + pos, 2) for pos, seen in ((3, first), (5, second)) if seen]
        yield name, helper + callers, expected
    for name, body, reaches_write in (
        ("trap_statement", "trap()", False),
        ("false_assertion", "assert(false)", False),
        ("conditional_assertion", "assert(flag)", True),
        ("nested_terminal_expression", "(if flag: trap() else: trap())", False),
        ("partial_terminal_branch", "(if flag: trap())", True),
        ("terminal_match_expression", "(match flag { true: trap(), false: assert(false) })", False),
        ("terminal_trust_expression", "(trust { trap() })", False),
        ("discard_terminal_expression", "_ = (if flag: trap() else: trap())", False),
        ("terminal_initializer", "v uint = if flag: trap() else: trap()", False),
        ("partial_initializer", "v uint = if flag: trap() else: 1", True),
        ("normal_method_named_trap", "Probe{0}.trap()", True),
    ):
        prelude = "struct Probe: value uint\nProbe.trap() {}\n" if name == "normal_method_named_trap" else ""
        helper = prelude + header.replace("uses alloc:", "uses alloc panic:") + f" {body}\n {write}\n 1\n"
        expected = [("E132", helper.count("\n") + 3, 2)] if reaches_write else []
        yield name, helper + callers.replace("uses alloc:", "uses alloc panic:"), expected
    # Fieldless enums can reach the following write even when all named variants return.
    enum_header = header.replace("struct State", "enum Choice: Yes, No\nstruct State")
    enum_header = enum_header.replace("flag bool", "flag Choice")
    for wildcard in (False, True):
        arms = "  .Yes: return 0\n  .No: return 0\n"
        if wildcard:
            arms += "  _: return 0\n"
        helper = enum_header + f" match flag:\n{arms} {write}\n 1\n"
        expected = [] if wildcard else [("E132", helper.count("\n") + 3, 2)]
        name = "fieldless_exhaustive" if wildcard else "fieldless_unmatched_value"
        yield name, helper + callers.replace("flag bool", "flag Choice"), expected

    if deferred:
        # The last registered assignment runs before the pending write.
        helper = header + f" {write}\n defer {{ p=y }}\n 1\n"
        yield "lifo", helper + callers, [("E132", helper.count("\n") + 5, 2)]


def cases():
    yield from exit_cases(False)
    for name, source, expected in exit_cases(True):
        yield "defer_" + name, source, expected

    for name, size, iterable, body, prelude, stale in (
        ("empty_body", 0, "items", "visit()", "", False),
        ("empty_filter", 0, "items if probe()", "_=0", "probe() bool uses state:\n visit()\n true\n", False),
        ("one_body", 1, "items", "visit()", "", True),
        ("one_filter", 1, "items if probe()", "_=0", "probe() bool uses state:\n visit()\n true\n", True),
        ("effectful_iterable", 0, "source(items)", "_=0",
         "source(items uint[0]) uint[0] uses state:\n visit()\n items\n", True),
    ):
        source = f"""mut visits=0
visit() uses state: visits+=1
{prelude}scan(items uint[{size}]) uses state:
 for _ in {iterable}: {body}
f(items uint[{size}]) uint uses state:
 p=&visits
 scan(items)
 *p
"""
        expected = [("E130", len(source.splitlines()), 3)] if stale else []
        yield name, source, expected


def main():
    tools, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    passed = 0
    with tempfile.TemporaryDirectory(prefix="scfg_reach_") as folder:
        for total, (name, source, expected) in enumerate(cases(), 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            results = [check(tool, path) for tool in tools]
            wanted = Counter(expected)
            if matching_results(results) and results[0][:2] == (wanted, 0):
                passed += 1
            else:
                print("FAIL", name, results, "expected", wanted)
    print(f"Summary effects passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
