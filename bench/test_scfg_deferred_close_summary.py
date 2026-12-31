#!/usr/bin/env python3
"""Check close effects at callers after scoped deferred cleanup."""
import argparse
from collections import Counter
from itertools import chain
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .scfg_test_args import matching_results, parse_compilers
    from .test_scfg_cutover_gate import ROOT, check
else:
    from scfg_test_args import matching_results, parse_compilers
    from test_scfg_cutover_gate import ROOT, check


def cases():
    header = """struct Item: n uint
Item.close(): n=0
later(p *Item,flag bool):
"""
    caller = """show(flag bool) uint:
 a=Item{1}
 later(&a,flag)
 a.n
"""
    close = "defer p.close()"
    for name, body, state in (
        ("fallthrough", close, "closed"),
        ("return_after", f"{close}\n return", "closed"),
        ("guard_after", f"{close}\n flag else return", "closed"),
        ("guard_before", f"flag else return\n {close}", "possible"),
        ("return_before", f"return\n {close}", "open"),
        ("both_branches", f"if flag:\n  {close}\n  return\n else: {close}", "closed"),
        ("one_branch", f"if flag: {close}", "possible"),
        ("close_on_early_path", f"if flag:\n  p.close()\n  return\n {close}", "closed"),
        ("restore_last", f"defer {{ *p=Item{{2}} }}\n {close}", "open"),
        ("restore_last_on_return", f"defer {{ *p=Item{{2}} }}\n {close}\n return", "open"),
        ("restore_last_unless_early", f"if flag:\n  p.close()\n  return\n defer {{ *p=Item{{2}} }}\n {close}", "possible"),
        ("break_skips_restore", "for i..1:\n  p.close()\n  if flag: break\n  defer { *p=Item{2} }", "possible"),
        ("guard_break_skips_restore", "for i..1:\n  p.close()\n  flag else break\n  defer { *p=Item{2} }", "possible"),
        ("restore_before_loop_exit", "for i..1:\n  p.close()\n  defer { *p=Item{2} }\n  flag else break", "open"),
        ("restore_after_inner_exit", "for i..1:\n  p.close()\n  for j..1:\n   flag else break\n  defer { *p=Item{2} }", "open"),
        ("guard_continue_skips_restore", "for i..1:\n  p.close()\n  flag else continue\n  defer { *p=Item{2} }", "possible"),
        ("guard_continue_after_restore", "for i..1:\n  p.close()\n  defer { *p=Item{2} }\n  flag else continue", "open"),
        ("inner_zero_false", "for i..1:\n  for j..1:\n   if j!=0: defer p.close()", "open"),
        ("inner_zero_true", "for i..1:\n  for j..1:\n   if j==0: defer p.close()", "closed"),
        ("over_budget_break", "for i..5:\n  defer p.close()\n  break", "closed"),
        ("over_budget_return", "for i..5:\n  defer p.close()\n  return", "closed"),
        ("over_budget_restore", "p.close()\n for i..5:\n  defer { *p=Item{2} }\n  break", "open"),
        ("selected_index", "for i in 0..5 if i==1+1:\n  defer p.close()\n  break", "closed"),
        ("selected_endpoint", "for i in 0..=0xffffffffffffffff if 0xffffffffffffffff==i:\n  defer p.close()\n  break", "closed"),
        ("exclusive_endpoint", "for i in 6..11 if i==11:\n  defer p.close()\n  break", "open"),
        ("nested_selection", "for j..2:\n  for i in 0..3 if i==0:\n   defer p.close()\n   break\n  break", "closed"),
        ("dynamic_selection", "for i in 0..5 if i==(if flag: 0 else: 17):\n  defer p.close()\n  break", "possible"),
        ("over_budget_filter", "for i in 0..5 if flag:\n  defer p.close()\n  break", "possible"),
        ("over_budget_filter_false", "for i in 0..5 if false:\n  defer p.close()\n  break", "open"),
        ("inclusive_full_width", "for i in 0..=0xffffffffffffffff:\n  defer p.close()\n  break", "closed"),
        ("array_break", "for i in [1,2,3]:\n  defer p.close()\n  break", "closed"),
        ("nested_budget_restore", "for i..2:\n  p.close()\n  for j..3:\n   defer { *p=Item{2} }\n   break\n  break", "open"),
    ):
        helper = header + f" {body}\n"
        line = helper.count("\n")
        expected = [("E123", line + offset, 2) for offset in (
            (3, 4) if state == "possible" else (4,) if state == "closed" else ()
        )]
        yield name, helper + caller, expected

    # A second replacement overwrites a live owner inside the helper.
    repeat = " p.close()\n for i..5:\n  defer { *p=Item{2} }\n"
    yield "repeated_restore", header + repeat + caller, [("E123", 6, 11)]


def binding_cases():
    # Each caller owns one argument so the effects on x, y and z are independent.
    value = "if flag { 0 } else { p=y; 1 }"
    leave = f"flag else return ({value})"
    for name, body in (
        ("return", leave),
        ("fail", f"flag else fail bad({value})"),
        ("loop", f"for i..1:\n  {leave}"),
        ("earlier", f"if skip: return 2\n {leave}"),
    ):
        failing = name == "fail"
        result = "uint!bad(uint)" if failing else "uint"
        recover = " !bad(n): n" if failing else ""
        text = f"""struct Item: n uint
Item.close(): n=0
later(x,y,z *Item,flag,skip bool) {result}:
 p=x
 defer p.close()
 defer z.close()
 {body}
 3
"""
        # Rebinding a managed pointer is itself an error. Check its location separately.
        lines = text.splitlines()
        expected = [("E123", len(lines) - 1, lines[-2].index("p=y") + 1)]
        for slot in "xyz":
            args = ",".join("&a" if target == slot else target for target in "xyz")
            text += f"show_{slot}(x,y,z *Item,flag,skip bool) uint:\n a=Item{{1}}\n _=later({args},flag,skip){recover}\n a.n\n"
            last = text.count("\n")
            if slot != "z":
                expected.append(("E123", last - 1, 4))
            expected.append(("E123", last, 2))
        yield "binding_" + name, text, expected


def check_transfer(binary):
    # A second close of the same formal can leave the caller mask unchanged.
    path = ROOT / "selfhost/src/scfg_sum_transfer_test.qq"
    result = subprocess.run(
        [binary, "test", "-t", "interp", "--no-cache", "--json", path],
        cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")), capture_output=True, text=True, timeout=90,
    )
    report = json.loads(result.stdout)
    if result.returncode or (report.get("total"), report.get("passed")) != (1, 1):
        raise AssertionError(("guard cleanup transfer", report, result.stderr))


def fieldless_cases():
    # A cast can supply an unlisted value. Only a wildcard covers that path.
    for kind in ("Choice", "*Choice"):
        for wildcard in (False, True):
            for action, effect in (("post", "return"), ("arm", "defer p.close()"), ("reset", "*p=Item{2}")):
                header = "enum Choice: Yes, No\nstruct Item: n uint\nItem.close(): n=0\n"
                text = header + f"later(p *Item,flag {kind}):\n"
                if action == "reset":
                    text += " p.close()\n"
                text += " match flag:\n"
                for pattern in [".Yes", ".No"] + (["_"] if wildcard else []):
                    text += f"  {pattern}: {effect}\n"
                if action == "post":
                    text += " defer p.close()\n"
                text += f"show(flag {kind}) uint:\n a=Item{{1}}\n later(&a,flag)\n a.n\n"
                last = text.count("\n")
                lines = (last - 1, last) if not wildcard else (last,) if action == "arm" else ()
                name = ("ptr-" if kind.startswith("*") else "value-") + ("all-" if wildcard else "named-")
                yield name + action, text, [("E123", line, 2) for line in lines]


def loop_back_edge_cases():
    header = "struct Item: n uint\nItem.close(): n=0\n"
    caller = "show(flag,skip bool) uint:\n a=Item{{1}}\n later({args}&a,flag,skip)\n a.n\n"
    for name, body, closed in (
        ("continue_return", 'for i..2:\n  if flag&&i==1: return\n  if i==0: defer p.close()\n  continue\n *p=Item{2}', True),
        ("final_iteration_close", 'for i..2:\n  if flag&&i==0: return\n  if i==1: defer p.close()\n  continue\n *p=Item{2}', False),
        ("final_iteration_guard", 'for i..=1:\n  !flag||i!=0 else return\n  if i==1: defer p.close()\n  continue\n *p=Item{2}', False),
        ("first_iteration_break", 'for i..2:\n  i!=0 else break\n  defer p.close()\n _=flag', False),
        ("filter_skips_first_close", 'for i in 0..2 if i!=0:\n  if flag: return\n  if i==0: defer p.close()\n *p=Item{2}', False),
        ("shadowed_index", 'for i..2:\n  if flag&&i==1:\n   for i..1:\n    if i==0: defer p.close()\n   return\n *p=Item{2}', True),
        ('short_circuit_skips_close', 'for i..2:\n  if i<2||trust { defer p.close(); true }:\n   if flag: return', False),
        ('short_circuit_close_after_return', 'for i..2:\n  if i==0||trust { defer p.close(); true }:\n   if flag&&i==0: return\n *p=Item{2}', False),
        ('short_circuit_close_before_return', 'for i..2:\n  if i==1||trust { defer p.close(); true }:\n   if flag&&i==0: return\n *p=Item{2}', True),
        ("elif_false_edge", "if flag: return\n elif trust { defer p.close(); skip }: *p=Item{2}", True),
        ("elif_restore_both", "if flag: return\n elif trust { defer p.close(); skip }: *p=Item{2}\n else: *p=Item{3}", False),
        ("counted_elif_false_edge", "for i..1:\n  if flag: return\n  elif trust { defer p.close(); skip }: *p=Item{2}", True),
        ("final_iteration_elif", 'for i in 4..=5:\n  if i==4:\n   if flag: return\n  elif i==5: defer p.close()\n *p=Item{2}', False),
        (
            "inclusive_upper_limit",
            'for i in 0xfffffffffffffffc..=0xffffffffffffffff:\n'
            '  if flag&&i==0xfffffffffffffffc: return\n'
            '  if i==0xffffffffffffffff: defer p.close()\n'
            ' *p=Item{2}',
            False,
        ),
        ("fallthrough_return", 'for i..2:\n  if flag&&i==1: return\n  if i==0: defer p.close()\n *p=Item{2}', True),
        ("guard_continue_return", 'for i..2:\n  if flag&&i==1: return\n  if i==0: defer p.close()\n  flag else continue\n *p=Item{2}', True),
        ('filtered', 'for i in 0..2 if !skip||i==0:\n  if flag&&i==1: return\n  if i==0: defer p.close()\n  continue\n *p=Item{2}', True),
        ('break-sibling', 'for i..2:\n  if skip&&i==0:\n   defer p.close()\n   break\n  if flag&&i==1: return\n *p=Item{2}', False),
        ('restore-on-entry', 'for i..2:\n  *p=Item{3}\n  if flag&&i==1: return\n  if i==0: defer p.close()\n  continue\n *p=Item{2}', False),
        ('optional-restore-on-entry', 'for i..2:\n  if skip: *p=Item{3}\n  if flag&&i==1: return\n  if i==0: defer p.close()\n  continue\n *p=Item{2}', True),
        ('restore-on-edge', 'for i..2:\n  if flag&&i==1: return\n  defer { *p=Item{3} }\n  defer p.close()\n  continue\n *p=Item{2}', False),
        ('restore-on-return', 'for i..2:\n  if flag&&i==1:\n   defer { *p=Item{3} }\n   return\n  if i==0: defer p.close()\n  continue\n *p=Item{2}', False),
        ('one-iteration', 'for i..1:\n  if flag: return\n  defer p.close()\n  continue\n *p=Item{2}', False),
        ('one-iteration-folded', 'for i..(1+0):\n  if flag: return\n  defer p.close()\n  continue\n *p=Item{2}', False),
        ('empty-range-folded', 'for i..(1-1):\n  defer p.close()\n  continue\n _=flag', False),
        ('while-false', 'while false:\n  defer p.close()\n  continue\n _=flag', False),
        ('while-true-break', 'while true:\n  if flag: break\n  defer p.close()\n  continue\n *p=Item{2}', False),
        ('empty-range', 'for i..0:\n  defer p.close()\n  continue\n _=flag', False),
        ('nested-continue', 'for i..2:\n  if flag&&i==1: return\n  for j..1:\n   if i==0: defer p.close()\n   continue\n  continue\n *p=Item{2}', True),
        ('nested-break-cleared', 'for i..2:\n  if flag&&i==1: return\n  for j..1:\n   if i==0: defer p.close()\n   break\n  *p=Item{3}\n  continue\n *p=Item{2}', False),
        ('while-continue', 'i=0\n while i<2:\n  if flag&&i==1: return\n  if i==0: defer p.close()\n  i+=1\n  continue\n *p=Item{2}', True),
        ('wide-continue', 'for i..2:\n  if flag&&i==1: return\n  if i==0: defer p.close()\n  continue\n *p=Item{2}', True),
        ('wide-restore-on-entry', 'for i..2:\n  *p=Item{3}\n  if flag&&i==1: return\n  if i==0: defer p.close()\n  continue\n *p=Item{2}', False),
    ):
        params, args = "", ""
        if name.startswith("wide-"):
            params = ",".join(f"arg{i}" for i in range(64)) + " uint,"
            args = "0," * 64
        helper = header + f"later({params}p *Item,flag,skip bool):\n {body}\n"
        caller_line = helper.count("\n") + 1
        expected = [("E123", caller_line + offset, 2) for offset in (2, 3)] if closed else []
        yield name, helper + caller.format(args=args), expected


# The body can diagnose an extra close or restore even when the caller stays open.
# Permit each known helper site once. All caller diagnostics are required exactly.
HELPER_SITES = {
    "guard_continue_skips_restore": [(5, 3)],
    "inner_zero_false": [(6, 19)],
    "inner_zero_true": [(6, 19)],
    "continue_return": [(6, 18), (8, 2)],
    "final_iteration_close": [(6, 18), (8, 2)],
    "final_iteration_guard": [(6, 18), (8, 2)],
    "first_iteration_break": [(6, 9)],
    "filter_skips_first_close": [(6, 18), (7, 2)],
    "shadowed_index": [(7, 20), (9, 2)],
    "short_circuit_close_after_return": [(7, 2)],
    "short_circuit_close_before_return": [(7, 2)],
    "final_iteration_elif": [(7, 20), (8, 2)],
    "inclusive_upper_limit": [(6, 35), (7, 2)],
    "fallthrough_return": [(6, 18), (7, 2)],
    "guard_continue_return": [(6, 18), (8, 2)],
    "filtered": [(6, 18), (8, 2)],
    "break-sibling": [(9, 2)],
    "restore-on-entry": [(5, 3), (9, 2)],
    "optional-restore-on-entry": [(5, 12), (7, 18), (9, 2)],
    "restore-on-edge": [(9, 2)],
    "restore-on-return": [(6, 12), (8, 18), (10, 2)],
    "one-iteration": [(6, 9), (8, 2)],
    "one-iteration-folded": [(6, 9), (8, 2)],
    "while-true-break": [(6, 9), (8, 2)],
    "nested-continue": [(7, 19), (10, 2)],
    "nested-break-cleared": [(9, 3), (11, 2)],
    "while-continue": [(7, 18), (10, 2)],
    "wide-continue": [(6, 18), (8, 2)],
    "wide-restore-on-entry": [(5, 3), (9, 2)],
}


def main():
    binaries, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    check_transfer(binaries[-1])
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    passed = 0
    with tempfile.TemporaryDirectory(prefix="scfg_deferred_close_", dir=target) as folder:
        rows_to_check = chain(cases(), loop_back_edge_cases(), fieldless_cases(), binding_cases())
        for total, (name, source, expected) in enumerate(rows_to_check, 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            observed = [check(binary, path) for binary in binaries]
            rows, other, _ = observed[0]
            wanted = Counter(expected)
            optional = Counter(("E123", line, col) for line, col in HELPER_SITES.get(name, ()))
            if not matching_results(observed) or other or not wanted <= rows <= wanted + optional:
                print("FAIL", name, [result[:2] for result in observed], "expected", wanted)
                continue
            passed += 1
    print(f"Deferred close summaries passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
